import { afterEach, describe, expect, it, vi } from "vitest";
import { prepareSessionPortrait } from "../src/lib/api.js";
import { isPortraitScene, parsePortraitOverlay, portraitRegion } from "../src/lib/portraitCrop.js";

afterEach(() => vi.unstubAllGlobals());

const sourcePhoto = new Blob(["source photo"], { type: "image/png" });
const uploadJpeg = new Blob(["encoded photo"], { type: "image/jpeg" });

function mockEncoder(width: number, height: number, outputs: Blob[]) {
  const bitmap = { width, height, close: vi.fn() };
  const context = { drawImage: vi.fn(), fillRect: vi.fn(), fillStyle: "" };
  const toBlob = vi.fn((callback: BlobCallback, _type: string, _quality: number) => {
    callback(outputs.shift() ?? null);
  });
  const decode = vi.fn(async () => bitmap);
  vi.stubGlobal("createImageBitmap", decode);
  vi.stubGlobal("document", { createElement: () => ({ width: 0, height: 0, getContext: () => context, toBlob }) });
  return { bitmap, decode, drawImage: context.drawImage, toBlob };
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

  it("encodes the upright full photo with a saved region as an integer-pixel face hint", async () => {
    const { bitmap, decode, drawImage, toBlob } = mockEncoder(403, 607, [uploadJpeg]);
    const prepared = await prepareSessionPortrait(sourcePhoto, { x: 0.75, y: 0.25, size: 0.543 });
    expect(prepared).toEqual({ jpeg: uploadJpeg, faceRegion: { x: 138 / 403, y: 97 / 607, width: 219 / 403, height: 219 / 607 } });
    expect(decode).toHaveBeenCalledExactlyOnceWith(sourcePhoto, { imageOrientation: "from-image" });
    expect(drawImage).toHaveBeenCalledExactlyOnceWith(bitmap, 0, 0, 403, 607, 0, 0, 403, 607);
    expect(toBlob).toHaveBeenCalledExactlyOnceWith(expect.any(Function), "image/jpeg", 0.88);
    expect(bitmap.close).toHaveBeenCalledOnce();
  });

  it("uses the whole image without crop metadata and reduces the long edge only if the JPEG is too large", async () => {
    const oversized = new Blob([new Uint8Array(5 * 1024 * 1024 + 1)], { type: "image/jpeg" });
    const { bitmap, drawImage } = mockEncoder(4000, 2000, [oversized, uploadJpeg]);
    await expect(prepareSessionPortrait(sourcePhoto)).resolves.toEqual({ jpeg: uploadJpeg });
    expect(drawImage.mock.calls).toEqual([
      [bitmap, 0, 0, 4000, 2000, 0, 0, 2048, 1024],
      [bitmap, 0, 0, 4000, 2000, 0, 0, 1024, 512],
    ]);
  });

  it("accepts bounded normalized regions and rejects unusable metadata", () => {
    const crop = { x: 0, y: 0, width: 1, height: 1 };
    const face = { x: 0.25, y: 0.25, width: 0.5, height: 0.5 };
    expect(parsePortraitOverlay({ crop, face })).toEqual({ crop, face });
    expect(parsePortraitOverlay({ crop, face, source: face })).toEqual({ crop, face, source: face });
    expect(parsePortraitOverlay(null)).toBeNull();
    expect(parsePortraitOverlay(undefined)).toBeUndefined();
    expect(parsePortraitOverlay({ crop })).toBeUndefined();
    expect(parsePortraitOverlay({ crop, face, source: null })).toBeUndefined();
    for (const invalid of [{ x: -0.1 }, { y: NaN }, { width: 0 }, { height: 0.8 }, { width: "0.5" }]) {
      expect(parsePortraitOverlay({ crop, face: { ...face, ...invalid } })).toBeUndefined();
      expect(parsePortraitOverlay({ face, crop: { ...face, ...invalid } })).toBeUndefined();
      expect(parsePortraitOverlay({ crop, face, source: { ...face, ...invalid } })).toBeUndefined();
    }
  });

  it("requires full-image scene geometry and known source padding for compositing", () => {
    const crop = { x: 0, y: 0, width: 1, height: 1 };
    const face = { x: 0.15, y: 0.2, width: 0.6, height: 0.45 };
    const source = { x: 0.125, y: 0, width: 0.75, height: 1 };
    expect(isPortraitScene({ crop, face, source })).toBe(true);
    expect(isPortraitScene({ crop, face })).toBe(false);
    expect(isPortraitScene({ crop: { ...crop, height: 0.8 }, face, source })).toBe(false);
  });

  it("accepts bounded painting patches only with known source padding", () => {
    const crop = { x: 0, y: 0, width: 1, height: 1 };
    const face = { x: 0.3, y: 0.25, width: 0.4, height: 0.5 };
    const region = { x: 0.4, y: 0.6, width: 0.1, height: 0.05 };
    const scene = { crop, face, source: crop };
    expect(parsePortraitOverlay({ ...scene, regions: [region] })).toEqual({ ...scene, regions: [region] });
    expect(parsePortraitOverlay({ crop, face, regions: [region] })).toBeUndefined();
    for (const invalid of [null, region, [], [region, region, region, region], [{ ...region, y: 0.99 }]]) {
      expect(parsePortraitOverlay({ ...scene, regions: invalid })).toBeUndefined();
    }
  });
});
