import { afterEach, describe, expect, it, vi } from "vitest";
import {
  advanceAlbum,
  albumPortraitMode,
  appendAlbumPhotos,
  DEFAULT_INTERVAL_MINUTES,
  EMPTY_ALBUM,
  prepareAlbumPhotos,
  removeAlbumPhoto,
  scheduleAlbumRotation,
  selectAlbumPhoto,
  setAlbumInterval,
  setAlbumPaintingMotion,
  setAlbumPortraitMode,
  setAlbumPhotoInteractive,
  setAlbumPortraitCrop,
  albumVoice,
  setAlbumVoice,
} from "../src/lib/album.js";
import { AUTO_VOICE, PITCH_RANGE, RATE_RANGE, validVoiceSettings, voiceParams } from "../src/lib/voices.js";

const image = (id: string, blob = new Blob([id])) => ({ id, name: `${id}.jpg`, blob });
const threePhotos = () => appendAlbumPhotos(EMPTY_ALBUM, [image("a"), image("b"), image("c")]);

describe("album selection", () => {
  it("retains import order and wraps rotation after the last photo", () => {
    const album = threePhotos();
    expect(album.photos.map((photo) => photo.id)).toEqual(["a", "b", "c"]);
    expect(album.currentPhotoId).toBe("a");
    expect(advanceAlbum(album).currentPhotoId).toBe("b");
    expect(advanceAlbum(selectAlbumPhoto(album, "c")).currentPhotoId).toBe("a");
    expect(selectAlbumPhoto(album, "unknown")).toBe(album);
    expect(advanceAlbum(EMPTY_ALBUM)).toBe(EMPTY_ALBUM);
  });

  it("only changes the current photo if that photo was removed", () => {
    const album = selectAlbumPhoto(threePhotos(), "b");
    expect(removeAlbumPhoto(album, "c").currentPhotoId).toBe("b");
    const remaining = removeAlbumPhoto(album, "b");
    expect(remaining.currentPhotoId).toBe("c");
    const last = removeAlbumPhoto(remaining, "c");
    expect(last.currentPhotoId).toBe("a");
    expect(removeAlbumPhoto(last, "a").currentPhotoId).toBeNull();
  });

  it("requires manual role classification and retains it separately from selection", () => {
    const original = threePhotos();
    expect(original.photos.map((photo) => photo.interactive)).toEqual([false, false, false]);
    const album = setAlbumPhotoInteractive(original, "b", true);
    expect(album.currentPhotoId).toBe("a");
    expect(advanceAlbum(album).photos.map((photo) => photo.interactive)).toEqual([false, true, false]);
    expect(setAlbumPhotoInteractive(album, "b", true)).toBe(album);
  });

  it("allows legacy records to save and clear a crop while preserving the album photo", () => {
    const original = threePhotos();
    const legacy = original.photos[0];
    expect(legacy).not.toHaveProperty("portraitCrop");
    const crop = { x: 0.2, y: 0.6, size: 0.4 };
    const album = setAlbumPortraitCrop(original, "a", crop);

    expect(album.photos[0]?.portraitCrop).toEqual(crop);
    expect(album.photos[0]?.blob).toBe(legacy?.blob);
    expect(album.photos[1]).toBe(original.photos[1]);
    expect(album.currentPhotoId).toBe(original.currentPhotoId);
    expect(setAlbumPortraitCrop(album, "a").photos[0]).toEqual(legacy);
    expect(() => setAlbumPortraitCrop(original, "a", { ...crop, size: 0 })).toThrow(/重新设置/);
  });

  it("defaults both new photos and legacy painting preferences to whole-scene rendering", () => {
    const original = threePhotos();
    const [first, second, third] = original.photos;
    const legacy = {
      ...original, photos: [
        { ...first!, paintingMode: true, paintingMotion: true, portraitCrop: { x: 0.25, y: 0.5, size: 0.6 } },
        second!, third!,
      ],
    };
    expect(original.photos.map(albumPortraitMode)).toEqual(["whole_scene", "whole_scene", "whole_scene"]);
    expect(legacy.photos.map(albumPortraitMode)).toEqual(["whole_scene", "whole_scene", "whole_scene"]);
    expect(setAlbumPortraitMode(legacy, "a", "whole_scene")).toBe(legacy);
    const optedIn = setAlbumPortraitMode(legacy, "a", "painting");
    expect(optedIn.photos.map(albumPortraitMode)).toEqual(["painting", "whole_scene", "whole_scene"]);
    expect(optedIn.photos[0]).toEqual({ ...legacy.photos[0], portraitMode: "painting" });
    expect(optedIn.photos[1]).toBe(legacy.photos[1]);
    expect(optedIn.currentPhotoId).toBe(legacy.currentPhotoId);
    expect(setAlbumPortraitMode(optedIn, "a", "painting")).toBe(optedIn);
  });

  it("opts in to painting motion per photo and keeps the choice available after switching renderers", () => {
    const original = threePhotos();
    expect(original.photos[0]?.paintingMotion).toBeUndefined();
    expect(setAlbumPaintingMotion(original, "a", true)).toBe(original);

    const layered = setAlbumPortraitMode(original, "a", "painting", true);
    expect(layered.photos[0]).toMatchObject({ portraitMode: "painting", paintingMotion: true });
    expect(layered.photos[1]).toBe(original.photos[1]);
    expect(setAlbumPaintingMotion(layered, "a", true)).toBe(layered);

    const wholeScene = setAlbumPortraitMode(layered, "a", "whole_scene");
    expect(setAlbumPaintingMotion(wholeScene, "a", false)).toBe(wholeScene);
    const painting = setAlbumPortraitMode(wholeScene, "a", "painting");
    expect(painting.photos[0]).toMatchObject({ portraitMode: "painting", paintingMotion: true });
    expect(setAlbumPaintingMotion(painting, "a", false).photos[0]?.paintingMotion).toBe(false);
  });

  it("keeps an automatic voice for new and legacy photos and saves a valid choice per photo", () => {
    const original = threePhotos();
    expect(albumVoice(original.photos[0]!)).toEqual(AUTO_VOICE);
    expect(albumVoice({ voice: { voice: "en-US-JennyNeural", rate: 0, pitch: 0 } as never })).toEqual(AUTO_VOICE);
    expect(albumVoice({ voice: { rate: 500, pitch: 0 } })).toEqual(AUTO_VOICE);
    expect(setAlbumVoice(original, "a", AUTO_VOICE)).toBe(original);

    const chosen = setAlbumVoice(original, "a", { voice: "zh-CN-liaoning-XiaobeiNeural", rate: 15, pitch: -4 });
    expect(albumVoice(chosen.photos[0]!)).toEqual({ voice: "zh-CN-liaoning-XiaobeiNeural", rate: 15, pitch: -4 });
    expect(chosen.photos[1]).toBe(original.photos[1]);
    expect(setAlbumVoice(chosen, "a", { voice: "zh-CN-liaoning-XiaobeiNeural", rate: 15, pitch: -4 })).toBe(chosen);
    expect(() => setAlbumVoice(chosen, "a", { rate: 15.5, pitch: 0 })).toThrow(/声音设置无效/);
    expect(setAlbumVoice(chosen, "missing", AUTO_VOICE)).toBe(chosen);
  });
});

describe("voice parameters", () => {
  it("omits automatic and zero settings so the server defaults apply", () => {
    expect(voiceParams(AUTO_VOICE)).toEqual({});
    expect(voiceParams({ voice: "zh-HK-HiuMaanNeural", rate: 0, pitch: 8 })).toEqual({
      voice: "zh-HK-HiuMaanNeural", pitch: "+8Hz",
    });
    expect(voiceParams({ rate: -25, pitch: -30 })).toEqual({ rate: "-25%", pitch: "-30Hz" });
    expect(validVoiceSettings({ voice: undefined, rate: RATE_RANGE.max, pitch: PITCH_RANGE.min }))
      .toEqual({ rate: RATE_RANGE.max, pitch: PITCH_RANGE.min });
    expect(validVoiceSettings({ rate: RATE_RANGE.max + 1, pitch: 0 })).toBeUndefined();
    expect(validVoiceSettings(null)).toBeUndefined();
  });
});

describe("album import", () => {
  it("sets the Blob MIME type from the image signature", async () => {
    const [jpg, png, webp] = await prepareAlbumPhotos([
      new File([new Uint8Array([0xff, 0xd8, 0xff])], "photo.jpg"),
      new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])], "photo.png"),
      new File(["RIFF\0\0\0\0WEBP"], "photo.webp"),
    ]);
    expect([jpg?.blob.type, png?.blob.type, webp?.blob.type]).toEqual(["image/jpeg", "image/png", "image/webp"]);
  });

  it("rejects disguised non-images, oversized photos and oversized albums", async () => {
    await expect(prepareAlbumPhotos([
      new File(["<svg></svg>"], "fake.png", { type: "image/png" }),
    ])).rejects.toThrow(/JPEG、PNG 或 WebP/);
    const oversized = new Uint8Array(10 * 1024 * 1024 + 1);
    await expect(prepareAlbumPhotos([new File([oversized], "big.jpg")])).rejects.toThrow(/10 MB/);
    expect(() => appendAlbumPhotos(EMPTY_ALBUM, Array.from({ length: 31 }, (_, i) => image(String(i)))))
      .toThrow(/30 张/);
    const large = new Blob([oversized.subarray(0, -1)]);
    expect(() => appendAlbumPhotos(EMPTY_ALBUM, Array.from({ length: 11 }, (_, i) => image(String(i), large))))
      .toThrow(/100 MB/);
  });
});

describe("album rotation", () => {
  afterEach(() => vi.useRealTimers());

  it("waits for the default or chosen interval", () => {
    vi.useFakeTimers();
    const rotate = vi.fn();
    const album = threePhotos();
    expect(album.intervalMinutes).toBe(DEFAULT_INTERVAL_MINUTES);
    scheduleAlbumRotation(album, false, rotate);
    vi.advanceTimersByTime(299_999);
    expect(rotate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(rotate).toHaveBeenCalledOnce();

    scheduleAlbumRotation(setAlbumInterval(album, 2), false, rotate);
    vi.advanceTimersByTime(119_999);
    expect(rotate).toHaveBeenCalledOnce();
    vi.advanceTimersByTime(1);
    expect(rotate).toHaveBeenCalledTimes(2);
    expect(() => setAlbumInterval(album, 1.5)).toThrow();
  });

  it("cancels on pause and does not schedule during a call or when disabled", () => {
    vi.useFakeTimers();
    const rotate = vi.fn();
    const album = threePhotos();
    const cancel = scheduleAlbumRotation(album, false, rotate);
    expect(cancel).toBeDefined();
    vi.advanceTimersByTime(1000);
    cancel?.();
    expect(scheduleAlbumRotation(album, true, rotate)).toBeUndefined();
    expect(scheduleAlbumRotation({ ...album, rotationEnabled: false }, false, rotate)).toBeUndefined();
    expect(scheduleAlbumRotation(appendAlbumPhotos(EMPTY_ALBUM, [image("a")]), false, rotate)).toBeUndefined();
    vi.advanceTimersByTime(600_000);
    expect(rotate).not.toHaveBeenCalled();
  });
});
