import {
  validateCreateSessionResponse,
  type ConsentPayload,
  type CreateSessionRequest,
  type CreateSessionResponse,
  type HistoryMessage,
} from "@da/protocol";
import { portraitRegion, type NormalizedRect, type PortraitCrop, type PortraitRenderer } from "./portraitCrop.js";
import type { VoiceParams } from "./voices.js";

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
  request: { platform: string; appVersion: string; consent: ConsentPayload; history?: readonly HistoryMessage[];
    presentationAutoResume?: true },
  fetchImpl: FetchLike = fetch,
): Promise<CreateSessionResponse> {
  const body: CreateSessionRequest = {
    client: { platform: request.platform, app_version: request.appVersion },
    consent: request.consent,
    ...(request.history?.length ? { history: [...request.history] } : {}),
    ...(request.presentationAutoResume ? { presentation_auto_resume: true } : {}),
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
type PortraitUploadOptions = (
  | { layout: "scene"; faceRegion?: NormalizedRect; renderer?: Exclude<PortraitRenderer, "whole_scene"> }
  | { layout: "whole_scene" }
  | { layout?: "overlay" | "full"; framing?: "manual" }
) & { voice?: VoiceParams };

function setVoiceParams(params: URLSearchParams, voice: VoiceParams | undefined): void {
  for (const [name, value] of Object.entries(voice ?? {})) {
    if (typeof value === "string") params.set(name, value);
  }
}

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
  setVoiceParams(params, options.voice);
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

const VOICE_PREVIEW_HINTS: Record<string, string> = {
  VOICE_PREVIEW_BUSY: "试听太频繁，请稍后再试",
  VOICE_PREVIEW_UNAVAILABLE: "服务器尚未启用试听，请更新服务端",
  INVALID_VOICE: "服务器不支持这个声音设置",
};

/** MP3 of the server's fixed sample sentence; uses the client token because no session exists yet. */
export async function previewVoice(
  baseUrl: string,
  clientToken: string,
  voice: VoiceParams,
  fetchImpl: FetchLike = fetch,
): Promise<Blob> {
  const params = new URLSearchParams();
  setVoiceParams(params, voice);
  const res = await fetchImpl(`${baseUrl}/v1/tts/preview${params.size ? `?${params}` : ""}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${clientToken}` },
    signal: AbortSignal.timeout(10_000),
  });
  if (res.status === 404) throw new ApiError("服务器尚未支持试听，请更新服务端", 404, "Not Found");
  if (!res.ok) {
    const err = await failure(res, "试听");
    const hint = err.code ? VOICE_PREVIEW_HINTS[err.code] : undefined;
    throw hint ? new ApiError(hint, err.status, err.code) : err;
  }
  const audio = await res.blob();
  if (audio.size === 0) throw new ApiError("服务器返回了空的试听音频", res.status);
  return audio.type ? audio : new Blob([audio], { type: "audio/mpeg" });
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
/**
 * Keeps only the path and query of a URL the orchestrator handed out and puts them under the
 * configured orchestrator address, so a deck is never sent to (or images loaded from) another host.
 */
export function rebaseUrl(serverUrl: string, baseUrl: string): string {
  const url = new URL(serverUrl, baseUrl);
  return `${new URL(baseUrl).origin}${url.pathname}${url.search}`;
}

/** Send only locally configured media page numbers on the deck PUT. */
export function presentationUploadUrl(baseUrl: string, uploadUrl: string, videoSlides: readonly number[],
                                      websiteSlide?: number): string {
  const url = new URL(rebaseUrl(uploadUrl, baseUrl));
  url.searchParams.delete("video_slides");
  url.searchParams.delete("website_slide");
  for (const slide of videoSlides) url.searchParams.append("video_slides", String(slide));
  if (websiteSlide !== undefined) url.searchParams.set("website_slide", String(websiteSlide));
  return url.href;
}

/** Answers a presentation.file_request with the deck bytes. */
export async function uploadPresentation(
  baseUrl: string,
  uploadUrl: string,
  sessionToken: string,
  data: Uint8Array,
  fetchImpl: FetchLike = fetch,
): Promise<void> {
  const res = await fetchImpl(rebaseUrl(uploadUrl, baseUrl), {
    method: "PUT",
    headers: {
      "Content-Type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
      Authorization: `Bearer ${sessionToken}`,
    },
    body: new Blob([data as Uint8Array<ArrayBuffer>]),
    signal: AbortSignal.timeout(120_000),
  });
  if (!res.ok) throw await failure(res, "上传 PPT");
}

export async function fetchSlideImage(
  baseUrl: string,
  imageUrl: string,
  sessionToken: string,
  fetchImpl: FetchLike = fetch,
): Promise<Blob> {
  const res = await fetchImpl(rebaseUrl(imageUrl, baseUrl), {
    headers: { Authorization: `Bearer ${sessionToken}` },
    signal: AbortSignal.timeout(20_000),
  });
  if (!res.ok) throw await failure(res, "读取幻灯片");
  return res.blob();
}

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
