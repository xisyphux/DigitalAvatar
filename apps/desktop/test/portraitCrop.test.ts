import { afterEach, describe, expect, it, vi } from "vitest";
import { prepareSessionPortrait, setSessionPortrait } from "../src/lib/api.js";
import { mapPortraitOverlay, parsePortraitOverlay, portraitRegion } from "../src/lib/portraitCrop.js";

afterEach(() => vi.unstubAllGlobals());

const sourcePhoto = new Blob(["source photo"], { type: "image/png" });
const uploadJpeg = new Blob(["encoded photo"], { type: "image/jpeg" });

function mockEncoder(width: number, height: number, outputs: Blob[]) {
  const bitmap = { width, height, close: vi.fn() };
  const context = { drawImage: vi.fn(), fillRect: vi.fn(), fillStyle: "" };
  const toBlob = vi.fn((callback: BlobCallback, _type: string, _quality: number) => {
    callback(outputs.shift() ?? null);
  });
  vi.stubGlobal("createImageBitmap", vi.fn(async () => bitmap));
  vi.stubGlobal("document", { createElement: () => ({ width: 0, height: 0, getContext: () => context, toBlob }) });
  return { bitmap, drawImage: context.drawImage, toBlob };
}

describe("portrait region", () => {
  it("keeps a square inside the long or short image axis, including the edges", () => {
    expect(portraitRegion(900, 1500, { x: 1, y: 0, size: 0.4 }))
      .toEqual({ x: 540, y: 0, width: 360, height: 360 });
    expect(portraitRegion(1600, 800, { x: 0, y: 1, size: 1 }))
      .toEqual({ x: 0, y: 0, width: 800, height: 800 });
    expect(portraitRegion(900, 1500)).toEqual({ x: 0, y: 0, width: 900, height: 1500 });
    expect(() => portraitRegion(900, 1500, { x: 2, y: 0, size: 1 })).toThrow(/重新设置/);
  });

  it("encodes and uploads only the saved region using the same portrait endpoint", async () => {
    const { bitmap, drawImage, toBlob } = mockEncoder(4000, 3000, [uploadJpeg]);
    const { jpeg } = await prepareSessionPortrait(sourcePhoto, { x: 0.75, y: 0.25, size: 0.8 });
    expect(drawImage).toHaveBeenCalledExactlyOnceWith(bitmap, 1200, 150, 2400, 2400, 0, 0, 2048, 2048);
    expect(toBlob).toHaveBeenCalledExactlyOnceWith(expect.any(Function), "image/jpeg", 0.88);
    expect(bitmap.close).toHaveBeenCalledOnce();

    const fetch = vi.fn(async () => new Response(null, { status: 204 }));
    await setSessionPortrait("http://localhost:8100", "sess_1", "token", jpeg, fetch, "manual");
    expect(fetch).toHaveBeenCalledExactlyOnceWith("http://localhost:8100/v1/sessions/sess_1/avatar/portrait?framing=manual", expect.objectContaining({
      method: "PUT", body: uploadJpeg,
    }));
  });

  it("uses the whole image without crop metadata and reduces the long edge only if the JPEG is too large", async () => {
    const oversized = new Blob([new Uint8Array(5 * 1024 * 1024 + 1)], { type: "image/jpeg" });
    const { bitmap, drawImage } = mockEncoder(4000, 2000, [oversized, uploadJpeg]);
    await expect(prepareSessionPortrait(sourcePhoto)).resolves.toEqual({
      jpeg: uploadJpeg,
      uploadRegion: { x: 0, y: 0, width: 1, height: 1 },
    });
    expect(drawImage.mock.calls).toEqual([
      [bitmap, 0, 0, 4000, 2000, 0, 0, 2048, 1024],
      [bitmap, 0, 0, 4000, 2000, 0, 0, 1024, 512],
    ]);
  });

  it("maps the video crop into the integer region used to encode the original photo", async () => {
    mockEncoder(403, 607, [uploadJpeg]);
    const prepared = await prepareSessionPortrait(sourcePhoto, { x: 0.75, y: 0.25, size: 0.543 });
    expect(prepared).toEqual({ jpeg: uploadJpeg, uploadRegion: { x: 138 / 403, y: 97 / 607, width: 219 / 403, height: 219 / 607 } });
    const face = { x: 0.15, y: 0.2, width: 0.6, height: 0.45 };
    const mapped = mapPortraitOverlay(prepared.uploadRegion, { crop: { x: 0.25, y: 0.5, width: 0.5, height: 0.5 }, face });
    expect(mapped.crop.x).toBeCloseTo((138 + 0.25 * 219) / 403);
    expect(mapped.crop.y).toBeCloseTo((97 + 0.5 * 219) / 607);
    expect(mapped.crop.width).toBeCloseTo(0.5 * 219 / 403);
    expect(mapped.crop.height).toBeCloseTo(0.5 * 219 / 607);
    expect(mapped.face).toBe(face);
  });

  it("accepts bounded normalized regions and rejects unusable metadata", () => {
    const crop = { x: 0, y: 0, width: 1, height: 1 };
    const face = { x: 0.25, y: 0.25, width: 0.5, height: 0.5 };
    expect(parsePortraitOverlay({ crop, face })).toEqual({ crop, face });
    expect(parsePortraitOverlay(null)).toBeNull();
    expect(parsePortraitOverlay(undefined)).toBeUndefined();
    expect(parsePortraitOverlay({ crop })).toBeUndefined();
    for (const invalid of [{ x: -0.1 }, { y: NaN }, { width: 0 }, { height: 0.8 }, { width: "0.5" }]) {
      expect(parsePortraitOverlay({ crop, face: { ...face, ...invalid } })).toBeUndefined();
      expect(parsePortraitOverlay({ face, crop: { ...face, ...invalid } })).toBeUndefined();
    }
  });
});
