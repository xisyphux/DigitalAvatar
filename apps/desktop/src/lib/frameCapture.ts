import { MAX_FRAME_BASE64_CHARS, type FramePayload, type FrameRequestPayload, type SessionLimits } from "@da/protocol";

export interface FrameSize {
  width: number;
  height: number;
}

const MIN_SIDE = 16;
const MAX_SIDE = 1920;

/**
 * Output size for a `vision.frame_request`: never upscaled, width ≤ min(request.max_width,
 * limits.frame_max_width), both sides within the protocol range [16, 1920], aspect ratio kept.
 */
export function computeFrameSize(
  sourceWidth: number,
  sourceHeight: number,
  requestMaxWidth: number,
  limitMaxWidth: number,
): FrameSize | null {
  if (!(sourceWidth >= MIN_SIDE && sourceHeight >= MIN_SIDE)) return null;
  let width = Math.floor(Math.min(sourceWidth, requestMaxWidth, limitMaxWidth, MAX_SIDE));
  if (width < MIN_SIDE) return null;
  let height = Math.round((sourceHeight * width) / sourceWidth);
  if (height > MAX_SIDE) {
    height = MAX_SIDE;
    width = Math.floor((sourceWidth * height) / sourceHeight);
  }
  if (width < MIN_SIDE || height < MIN_SIDE) return null;
  return { width, height };
}

export function base64Length(byteLength: number): number {
  return 4 * Math.ceil(byteLength / 3);
}

/** Mirrors the orchestrator's check: `len(data_b64) * 3 // 4 <= max_frame_bytes` and the schema's maxLength. */
export function fitsFrameBudget(byteLength: number, maxFrameBytes: number): boolean {
  const b64 = base64Length(byteLength);
  return b64 <= MAX_FRAME_BASE64_CHARS && Math.floor((b64 * 3) / 4) <= maxFrameBytes;
}

export interface EncodeAttempt extends FrameSize {
  quality: number;
}

const MIN_QUALITY = 0.3;

/** Encoding attempts in order: lower JPEG quality first, then shrink by 25% and retry. */
export function encodeAttempts(initial: FrameSize, quality: number, maxAttempts = 12): EncodeAttempt[] {
  const q0 = Math.min(1, Math.max(MIN_QUALITY, quality));
  const qualities = [...new Set([q0, Math.max(MIN_QUALITY, q0 - 0.15), Math.max(MIN_QUALITY, q0 - 0.3)])];
  const out: EncodeAttempt[] = [];
  let size: FrameSize = initial;
  while (out.length < maxAttempts) {
    for (const q of qualities) {
      if (out.length >= maxAttempts) break;
      out.push({ ...size, quality: Math.round(q * 100) / 100 });
    }
    const width = Math.floor(size.width * 0.75);
    const height = Math.floor(size.height * 0.75);
    if (width < MIN_SIDE || height < MIN_SIDE) break;
    size = { width, height };
  }
  return out;
}

export type FrameEncoder = (attempt: EncodeAttempt) => Promise<Uint8Array>;

export interface EncodedFrame extends EncodeAttempt {
  bytes: Uint8Array;
}

/** Tries {@link encodeAttempts} until the result fits; null if nothing fits. */
export async function encodeWithinBudget(
  initial: FrameSize,
  quality: number,
  maxFrameBytes: number,
  encode: FrameEncoder,
): Promise<EncodedFrame | null> {
  for (const attempt of encodeAttempts(initial, quality)) {
    const bytes = await encode(attempt);
    if (bytes.byteLength > 0 && fitsFrameBudget(bytes.byteLength, maxFrameBytes)) return { ...attempt, bytes };
  }
  return null;
}

/** Raw base64 (no `data:` prefix). */
export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/** Canvas-based JPEG encoder for a video element (browser only). */
export function canvasJpegEncoder(video: HTMLVideoElement): FrameEncoder {
  const canvas = document.createElement("canvas");
  return async ({ width, height, quality }) => {
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("2D canvas unavailable");
    ctx.drawImage(video, 0, 0, width, height);
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    if (!blob) return new Uint8Array();
    return new Uint8Array(await blob.arrayBuffer());
  };
}

/**
 * Captures one frame for a server request. Callers must check camera-upload consent first;
 * this is only ever invoked in response to `vision.frame_request`.
 */
export async function captureFrame(
  sourceWidth: number,
  sourceHeight: number,
  request: FrameRequestPayload,
  limits: SessionLimits,
  encode: FrameEncoder,
  capturedAtMs: number,
): Promise<FramePayload | null> {
  const size = computeFrameSize(sourceWidth, sourceHeight, request.max_width, limits.frame_max_width);
  if (!size) return null;
  const encoded = await encodeWithinBudget(size, request.jpeg_quality, limits.max_frame_bytes, encode);
  if (!encoded) return null;
  return {
    request_id: request.request_id,
    mime: "image/jpeg",
    width: encoded.width,
    height: encoded.height,
    captured_at_ms: Math.round(capturedAtMs),
    data_b64: bytesToBase64(encoded.bytes),
  };
}
