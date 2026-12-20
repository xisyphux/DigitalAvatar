import { randomUUID } from "node:crypto";
import { constants } from "node:fs";
import fs, { type FileHandle } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import type { SkillFile } from "./api.js";
import { isPresentationVideoPath, presentationVideoDirectives } from "./presentationVideoPolicy.js";
import { APP_ORIGIN } from "./security.js";

export const PRESENTATION_VIDEO_ROUTE = "/_presentation-video/";
const MAX_VIDEO_BYTES = 512 * 1024 * 1024;
const VIDEO_LEASE_MS = 210_000;
const CHUNK_BYTES = 256 * 1024;

interface VideoLease {
  id: string;
  file: FileHandle;
  size: number;
  expiry: ReturnType<typeof setTimeout>;
}

function leaseId(url: string): string | null {
  const parsed = URL.parse(url);
  if (!parsed || `${parsed.protocol}//${parsed.host}` !== APP_ORIGIN || parsed.search || parsed.hash ||
      parsed.username || parsed.password || !parsed.pathname.startsWith(PRESENTATION_VIDEO_ROUTE)) return null;
  const id = parsed.pathname.slice(PRESENTATION_VIDEO_ROUTE.length);
  return /^[0-9a-f-]{36}$/.test(id) ? id : null;
}

export function videoRange(header: string, size: number): { start: number; end: number } | null {
  const parts = /^bytes=(\d*)-(\d*)$/i.exec(header);
  if (!parts || (!parts[1] && !parts[2])) return null;
  const first = Number(parts[1]);
  const last = parts[2] ? Number(parts[2]) : size - 1;
  if (!Number.isSafeInteger(first) || !Number.isSafeInteger(last)) return null;
  const start = parts[1] ? first : Math.max(0, size - last);
  const end = parts[1] ? Math.min(size - 1, last) : size - 1;
  return start <= end ? { start, end } : null;
}

function allowsVideo(skills: SkillFile[], requested: string): boolean {
  return skills.some((skill) => {
    if (!skill.enabled) return false;
    const body = /^\s*---\r?\n[\s\S]*?\r?\n---[ \t]*\r?\n([\s\S]*)$/.exec(skill.text)?.[1];
    return body !== undefined && presentationVideoDirectives(body).some(({ path: file }) => file === requested);
  });
}

/** Short-lived opaque media URLs, with one open, validated file descriptor per trusted window. */
export class PresentationVideoFiles {
  private readonly pending = new Map<number, symbol>();
  private readonly leases = new Map<number, VideoLease>();

  closeOwner(owner: number): void {
    this.pending.delete(owner);
    const lease = this.leases.get(owner);
    if (!lease) return;
    this.leases.delete(owner);
    clearTimeout(lease.expiry);
    void lease.file.close().catch(() => undefined);
  }

  close(owner: number, url: unknown): void {
    const id = typeof url === "string" ? leaseId(url) : null;
    if (id && this.leases.get(owner)?.id === id) this.closeOwner(owner);
  }

  async open(owner: number, requested: unknown, readSkills: () => Promise<SkillFile[]>): Promise<string> {
    this.closeOwner(owner);
    const pending = Symbol();
    this.pending.set(owner, pending);
    let file: FileHandle | undefined;
    try {
      if (typeof requested !== "string") throw new Error("invalid path");
      const name = requested.trim().normalize("NFC");
      if (!isPresentationVideoPath(name) || !allowsVideo(await readSkills(), name)) throw new Error("denied path");
      const fullPath = name.startsWith("~") ? path.join(os.homedir(), name.slice(2)) : name;
      if (!path.isAbsolute(fullPath) || /^[\\/]{2}/.test(fullPath)) throw new Error("not a local file");
      if (!(await fs.lstat(fullPath)).isFile()) throw new Error("not a regular file");
      const flags = process.platform === "win32" ? constants.O_RDONLY
        : constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK;
      file = await fs.open(fullPath, flags);
      const info = await file.stat();
      if (!info.isFile() || info.size < 12 || info.size > MAX_VIDEO_BYTES) throw new Error("invalid video size");
      const head = Buffer.alloc(12);
      const signature = await file.read(head, 0, head.length, 0);
      if (signature.bytesRead !== head.length || head.toString("ascii", 4, 8) !== "ftyp") throw new Error("invalid MP4");
      if (this.pending.get(owner) !== pending) throw new Error("stale video");
      const id = randomUUID();
      const expiry = setTimeout(() => this.close(owner, `${APP_ORIGIN}${PRESENTATION_VIDEO_ROUTE}${id}`), VIDEO_LEASE_MS);
      expiry.unref();
      this.leases.set(owner, { id, file, size: info.size, expiry });
      file = undefined;
      return `${APP_ORIGIN}${PRESENTATION_VIDEO_ROUTE}${id}`;
    } catch {
      throw new Error("无法打开已启用技能中的本地 MP4，请检查文件和权限。");
    } finally {
      if (this.pending.get(owner) === pending) this.pending.delete(owner);
      if (file) await file.close().catch(() => undefined);
    }
  }

  serve(request: Request): Response {
    const id = leaseId(request.url);
    const entry = id && [...this.leases].find(([, current]) => current.id === id);
    if (!entry) return new Response(null, { status: 404 });
    const [owner, lease] = entry;
    const range = request.headers.get("range");
    const bytes = range === null ? { start: 0, end: lease.size - 1 } : videoRange(range, lease.size);
    if (!bytes) return new Response(null, { status: 416, headers: { "Content-Range": `bytes */${lease.size}` } });
    const headers = new Headers({
      "Content-Type": "video/mp4", "Content-Length": String(bytes.end - bytes.start + 1),
      "Accept-Ranges": "bytes", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    });
    if (range !== null) headers.set("Content-Range", `bytes ${bytes.start}-${bytes.end}/${lease.size}`);
    let offset = bytes.start;
    const stream = request.method === "HEAD" ? null : new ReadableStream<Uint8Array>({
      pull: async (controller) => {
        if (offset > bytes.end || this.leases.get(owner) !== lease) {
          controller.close();
          return;
        }
        const buffer = new Uint8Array(Math.min(CHUNK_BYTES, bytes.end - offset + 1));
        const { bytesRead } = await lease.file.read(buffer, 0, buffer.length, offset);
        if (!bytesRead) {
          controller.error(new Error("视频文件已更改"));
          return;
        }
        offset += bytesRead;
        controller.enqueue(buffer.subarray(0, bytesRead));
      },
    });
    return new Response(stream, { status: range === null ? 200 : 206, headers });
  }
}
