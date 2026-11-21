import {
  validateCreateSessionResponse,
  type ConsentPayload,
  type CreateSessionRequest,
  type CreateSessionResponse,
} from "@da/protocol";
import { portraitRegion, type NormalizedRect, type PortraitCrop, type PortraitRenderer } from "./portraitCrop.js";

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** Machine-readable `detail` from the orchestrator (e.g. `SESSION_LIMIT`), when present. */
    readonly code: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const STATUS_HINTS: Record<number, string> = {
  401: "访问令牌无效或已过期",
  403: "没有权限",
  404: "会话不存在或已过期",
  429: "并发会话数已达上限，请稍后再试",
};

/** Extracts FastAPI-style `{"detail": ...}` error text from a response body. */
export function errorDetail(body: string): string | null {
  if (!body) return null;
  try {
    const data: unknown = JSON.parse(body);
    if (data && typeof data === "object" && "detail" in data) {
      const detail = (data as { detail: unknown }).detail;
      if (typeof detail === "string") return detail;
      return JSON.stringify(detail);
    }
  } catch {
    // not JSON
  }
  return body.length > 200 ? `${body.slice(0, 200)}…` : body;
}

async function failure(res: Response, what: string): Promise<ApiError> {
  const detail = errorDetail(await res.text().catch(() => ""));
  const hint = STATUS_HINTS[res.status];
  const message = [`${what}失败 (HTTP ${res.status})`, hint, detail].filter(Boolean).join("：");
  return new ApiError(message, res.status, detail);
}

export async function createSession(
  baseUrl: string,
  clientToken: string,
  request: { platform: string; appVersion: string; consent: ConsentPayload },
  fetchImpl: FetchLike = fetch,
): Promise<CreateSessionResponse> {
  const body: CreateSessionRequest = {
    client: { platform: request.platform, app_version: request.appVersion },
    consent: request.consent,
  };
  const res = await fetchImpl(`${baseUrl}/v1/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${clientToken}` },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await failure(res, "创建会话");
  const result = validateCreateSessionResponse(await res.json());
  if (!result.ok) throw new ApiError(`服务器返回的会话信息不符合协议：${result.errors.join("; ")}`, res.status);
  return result.value;
}

async function rejectsSceneLayout(response: Response, layout: "scene" | "whole_scene"): Promise<boolean> {
  const body: unknown = await response.clone().json().catch(() => null);
  if (!body || typeof body !== "object" || !("detail" in body) || !Array.isArray(body.detail)) return false;
  return body.detail.some((issue: unknown) => {
    if (!issue || typeof issue !== "object") return false;
    const { type, loc, input } = issue as Record<string, unknown>;
    return type === "literal_error" && input === layout && Array.isArray(loc)
      && loc.length === 2 && loc[0] === "query" && loc[1] === "layout";
  });
}

/** Upload the explicitly selected portrait before WebRTC signaling. */
type PortraitUploadOptions =
  | { layout: "scene"; faceRegion?: NormalizedRect; renderer?: Exclude<PortraitRenderer, "whole_scene"> }
  | { layout: "whole_scene" }
  | { layout?: "overlay" | "full"; framing?: "manual" };

export async function setSessionPortrait(
  baseUrl: string,
  sessionId: string,
  sessionToken: string,
  portrait: Blob,
  fetchImpl: FetchLike = fetch,
  options: PortraitUploadOptions = {},
): Promise<void> {
  const params = new URLSearchParams();
  const { layout } = options;
  if (layout) params.set("layout", layout);
  if (layout === "scene") {
    const { faceRegion, renderer } = options;
    if (renderer) params.set("renderer", renderer);
    if (faceRegion) {
      const { x, y, width, height } = faceRegion;
      params.set("face_region", [x, y, width, height].join(","));
    }
  } else if (layout !== "whole_scene" && options.framing) {
    params.set("framing", options.framing);
  }
  const url = `${baseUrl}/v1/sessions/${encodeURIComponent(sessionId)}/avatar/portrait`;
  const upload = (query: string) => fetchImpl(url + query, {
    method: "PUT",
    headers: { "Content-Type": portrait.type, Authorization: `Bearer ${sessionToken}` },
    body: portrait,
    signal: AbortSignal.timeout(15_000),
  });
  let res = await upload(params.size ? `?${params}` : "");
  if (layout === "scene" && res.status === 422 && await rejectsSceneLayout(res, layout)) res = await upload("");
  if (layout === "whole_scene" && res.status === 422 && await rejectsSceneLayout(res, layout)) {
    throw new ApiError("服务器版本暂不支持整图渲染，请更新服务端", 422, "WHOLE_SCENE_UNAVAILABLE");
  }
  if (res.status === 404) {
    const err = await failure(res, "上传角色照片");
    if (err.code === "Not Found") throw new ApiError("服务器尚未接入照片角色，请升级服务端", 404, err.code);
    throw err;
  }
  if (!res.ok) throw await failure(res, "上传角色照片");
}

const MAX_PORTRAIT_BYTES = 5 * 1024 * 1024;

/** Encode the whole upright photo and optionally indicate which region to search for a face. */
export async function prepareSessionPortrait(
  photo: Blob,
  crop?: PortraitCrop,
): Promise<{ jpeg: Blob; faceRegion?: NormalizedRect }> {
  const bitmap = await createImageBitmap(photo, { imageOrientation: "from-image" }).catch(() => {
    throw new Error("无法读取角色照片，请换一张照片再试");
  });
  try {
    const { width, height } = bitmap;
    const region = crop ? portraitRegion(width, height, crop) : undefined;
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("无法准备角色照片");
    const encode = (maxSide: number) => new Promise<Blob>((resolve, reject) => {
      const scale = Math.min(1, maxSide / Math.max(width, height));
      canvas.width = Math.max(1, Math.round(width * scale));
      canvas.height = Math.max(1, Math.round(height * scale));
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bitmap, 0, 0, width, height, 0, 0, canvas.width, canvas.height);
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error("无法压缩角色照片"));
      }, "image/jpeg", 0.88);
    });
    let jpeg = await encode(2048);
    if (jpeg.size > MAX_PORTRAIT_BYTES) jpeg = await encode(1024);
    if (jpeg.size > MAX_PORTRAIT_BYTES) throw new Error("角色照片压缩后仍超过 5 MiB，请换一张照片");
    return {
      jpeg,
      ...(region && {
        faceRegion: {
          x: region.x / width,
          y: region.y / height,
          width: region.width / width,
          height: region.height / height,
        },
      }),
    };
  } finally {
    bitmap.close();
  }
}

/** Best-effort session deletion. A 404 counts as success (already gone). */
export async function deleteSession(
  baseUrl: string,
  sessionId: string,
  sessionToken: string,
  fetchImpl: FetchLike = fetch,
): Promise<void> {
  const res = await fetchImpl(`${baseUrl}/v1/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${sessionToken}` },
    keepalive: true,
  });
  if (!res.ok && res.status !== 404) throw await failure(res, "结束会话");
}

/** Platform label sent in `client.platform`, e.g. `electron-macos`. */
export function detectPlatform(userAgent: string, shell: "electron" | "web"): string {
  const os = /Windows/i.test(userAgent)
    ? "windows"
    : /Mac OS X|Macintosh/i.test(userAgent)
      ? "macos"
      : /Linux/i.test(userAgent)
        ? "linux"
        : "unknown";
  return `${shell}-${os}`;
}
