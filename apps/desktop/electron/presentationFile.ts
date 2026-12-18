import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import type { PresentationReadResult } from "./api.js";

export type { PresentationReadResult };

export interface PresentationFs {
  stat(file: string): Promise<{ isFile(): boolean; size: number }>;
  readFile(file: string): Promise<Uint8Array>;
  homedir(): string;
}

const nodeFs: PresentationFs = {
  stat: (file) => fs.stat(file),
  readFile: (file) => fs.readFile(file),
  homedir: () => os.homedir(),
};

/**
 * Reads a `.pptx` for the PPT presenter. The renderer has already checked that the path is written in
 * the user's own skill; here the main process only accepts absolute paths to regular `.pptx` files.
 */
export async function readPresentationFile(
  requested: string,
  maxBytes: number,
  io: PresentationFs = nodeFs,
): Promise<PresentationReadResult> {
  let file = requested.trim();
  if (file === "~" || file.startsWith("~/") || file.startsWith("~\\")) file = path.join(io.homedir(), file.slice(1));
  if (!path.isAbsolute(file) || file.includes("\0")) {
    return { ok: false, status: "unsupported", message: "需要完整的文件路径" };
  }
  if (path.extname(file).toLowerCase() !== ".pptx") {
    return { ok: false, status: "unsupported", message: "只支持 .pptx 文件" };
  }
  try {
    const info = await io.stat(file);
    if (!info.isFile()) return { ok: false, status: "not_found", message: "不是文件" };
    if (info.size > maxBytes) {
      return { ok: false, status: "too_large", message: `文件 ${Math.ceil(info.size / 1048576)} MB，超过上限` };
    }
    const data = await io.readFile(file);
    if (data.byteLength > maxBytes) return { ok: false, status: "too_large", message: "文件超过上限" };
    return { ok: true, name: path.basename(file), data };
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code;
    if (code === "ENOENT" || code === "ENOTDIR") return { ok: false, status: "not_found", message: "文件不存在" };
    if (code === "EACCES" || code === "EPERM") return { ok: false, status: "error", message: "没有读取权限" };
    return { ok: false, status: "error", message: err instanceof Error ? err.message.slice(0, 200) : String(err) };
  }
}
