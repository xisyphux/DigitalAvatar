import { newId } from "./ids.js";
import { validPortraitCrop, type PortraitCrop } from "./portraitCrop.js";
import { AUTO_VOICE, sameVoice, validVoiceSettings, type VoiceSettings } from "./voices.js";

export const MIN_INTERVAL_MINUTES = 1;
export const MAX_INTERVAL_MINUTES = 120;
export const DEFAULT_INTERVAL_MINUTES = 5;
export const ALBUM_ACCEPT = "image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp";

const MIB = 1024 * 1024;
const MAX_PHOTOS = 30;
const MAX_PHOTO_BYTES = 10 * MIB;
const MAX_ALBUM_BYTES = 100 * MIB;
const DATABASE = "da.desktop.album";
const PHOTOS = "photos";
const SETTINGS = "settings";
const PREFERENCES = "album";

export type AlbumPortraitMode = "whole_scene" | "painting";

export interface AlbumPhotoRecord {
  readonly id: string;
  readonly name: string;
  readonly blob: Blob;
  readonly interactive: boolean;
  readonly portraitCrop?: PortraitCrop;
  readonly portraitMode?: AlbumPortraitMode;
  /** Legacy preference. Only an explicit portraitMode opts in to painting in this version. */
  readonly paintingMode?: boolean;
  readonly paintingMotion?: boolean;
  /** Absent in photos saved by older builds, which speak with the automatic voice. */
  readonly voice?: VoiceSettings;
  readonly order: number;
}

interface AlbumPreferences {
  readonly currentPhotoId: string | null;
  readonly intervalMinutes: number;
  readonly rotationEnabled: boolean;
}

export interface AlbumSnapshot extends AlbumPreferences {
  readonly photos: readonly AlbumPhotoRecord[];
}

export type AlbumUpdate = (album: AlbumSnapshot) => AlbumSnapshot;
type NewAlbumPhoto = Pick<AlbumPhotoRecord, "id" | "name" | "blob">;

export const EMPTY_ALBUM: AlbumSnapshot = {
  photos: [], currentPhotoId: null, intervalMinutes: DEFAULT_INTERVAL_MINUTES, rotationEnabled: true,
};

function matchesBytes(header: Uint8Array, bytes: readonly number[], offset = 0): boolean {
  return bytes.every((value, index) => header[offset + index] === value);
}

function imageType(header: Uint8Array): string | null {
  if (matchesBytes(header, [0xff, 0xd8, 0xff])) return "image/jpeg";
  if (matchesBytes(header, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return "image/png";
  if (matchesBytes(header, [0x52, 0x49, 0x46, 0x46]) && matchesBytes(header, [0x57, 0x45, 0x42, 0x50], 8)) {
    return "image/webp";
  }
  return null;
}

export async function prepareAlbumPhotos(files: readonly File[]): Promise<NewAlbumPhoto[]> {
  if (files.length > MAX_PHOTOS) throw new Error(`相册最多可保存 ${MAX_PHOTOS} 张照片`);
  return Promise.all(files.map(async (file) => {
    if (file.size > MAX_PHOTO_BYTES) throw new Error(`「${file.name}」超过单张照片的 10 MB 上限`);
    const header = new Uint8Array(await file.slice(0, 12).arrayBuffer());
    const type = imageType(header);
    if (!type) throw new Error(`「${file.name}」需要使用 JPEG、PNG 或 WebP 格式`);
    return { id: newId(), name: file.name, blob: file.slice(0, file.size, type) };
  }));
}

export function appendAlbumPhotos(album: AlbumSnapshot, additions: readonly NewAlbumPhoto[]): AlbumSnapshot {
  if (additions.length === 0) return album;
  const count = album.photos.length + additions.length;
  if (count > MAX_PHOTOS) throw new Error(`相册最多可保存 ${MAX_PHOTOS} 张照片`);
  const bytes = [...album.photos, ...additions].reduce((total, photo) => total + photo.blob.size, 0);
  if (bytes > MAX_ALBUM_BYTES) throw new Error("照片总大小超过相册的 100 MB 上限");
  const nextOrder = (album.photos.at(-1)?.order ?? -1) + 1;
  const photos = [...album.photos, ...additions.map((photo, index) => ({
    ...photo, order: nextOrder + index, interactive: false,
  }))];
  return { ...album, photos, currentPhotoId: album.currentPhotoId ?? photos[0]?.id ?? null };
}

export function removeAlbumPhoto(album: AlbumSnapshot, id: string): AlbumSnapshot {
  const index = album.photos.findIndex((photo) => photo.id === id);
  if (index === -1) return album;
  const photos = album.photos.filter((photo) => photo.id !== id);
  const currentPhotoId = id === album.currentPhotoId
    ? photos[index]?.id ?? photos.at(-1)?.id ?? null
    : album.currentPhotoId;
  return { ...album, photos, currentPhotoId };
}

export function selectAlbumPhoto(album: AlbumSnapshot, id: string): AlbumSnapshot {
  if (id === album.currentPhotoId || !album.photos.some((photo) => photo.id === id)) return album;
  return { ...album, currentPhotoId: id };
}

export function setAlbumPhotoInteractive(album: AlbumSnapshot, id: string, interactive: boolean): AlbumSnapshot {
  if (!album.photos.some((photo) => photo.id === id && photo.interactive !== interactive)) return album;
  const photos = album.photos.map((photo) => photo.id === id ? { ...photo, interactive } : photo);
  return { ...album, photos };
}

export function albumPortraitMode(photo: Pick<AlbumPhotoRecord, "portraitMode">): AlbumPortraitMode {
  return photo.portraitMode === "painting" ? "painting" : "whole_scene";
}

export function setAlbumPortraitMode(
  album: AlbumSnapshot,
  id: string,
  portraitMode: AlbumPortraitMode,
  paintingMotion?: boolean,
): AlbumSnapshot {
  const current = album.photos.find((photo) => photo.id === id);
  if (!current || (albumPortraitMode(current) === portraitMode
    && (paintingMotion === undefined || current.paintingMotion === paintingMotion))) return album;
  const updated = { ...current, portraitMode };
  if (paintingMotion !== undefined) updated.paintingMotion = paintingMotion;
  const photos = album.photos.map((photo) => photo === current ? updated : photo);
  return { ...album, photos };
}

export function setAlbumPaintingMotion(album: AlbumSnapshot, id: string, enabled: boolean): AlbumSnapshot {
  const photo = album.photos.find((item) => item.id === id);
  return photo?.portraitMode === "painting" ? setAlbumPortraitMode(album, id, "painting", enabled) : album;
}

export function albumVoice(photo: Pick<AlbumPhotoRecord, "voice">): VoiceSettings {
  return validVoiceSettings(photo.voice) ?? AUTO_VOICE;
}

export function setAlbumVoice(album: AlbumSnapshot, id: string, voice: VoiceSettings): AlbumSnapshot {
  if (!validVoiceSettings(voice)) throw new Error("声音设置无效，请重新选择");
  const photo = album.photos.find((item) => item.id === id);
  if (!photo || sameVoice(albumVoice(photo), voice)) return album;
  const updated = { ...photo, voice };
  return { ...album, photos: album.photos.map((item) => item === photo ? updated : item) };
}

export function setAlbumPortraitCrop(album: AlbumSnapshot, id: string, crop?: PortraitCrop): AlbumSnapshot {
  if (crop && !validPortraitCrop(crop)) throw new Error("通话取景已失效，请重新设置");
  const photo = album.photos.find((item) => item.id === id);
  if (!photo || (!crop && !photo.portraitCrop)) return album;
  const updated = { ...photo };
  if (crop) updated.portraitCrop = crop;
  else delete updated.portraitCrop;
  return { ...album, photos: album.photos.map((item) => item === photo ? updated : item) };
}

function validInterval(minutes: number): boolean {
  return Number.isInteger(minutes) && minutes >= MIN_INTERVAL_MINUTES && minutes <= MAX_INTERVAL_MINUTES;
}

export function setAlbumInterval(album: AlbumSnapshot, intervalMinutes: number): AlbumSnapshot {
  if (!validInterval(intervalMinutes)) {
    throw new Error(`轮播间隔需要为 ${MIN_INTERVAL_MINUTES} 至 ${MAX_INTERVAL_MINUTES} 分钟的整数`);
  }
  return album.intervalMinutes === intervalMinutes ? album : { ...album, intervalMinutes };
}

export function advanceAlbum(album: AlbumSnapshot): AlbumSnapshot {
  if (album.photos.length < 2) return album;
  const index = album.photos.findIndex((photo) => photo.id === album.currentPhotoId);
  const next = album.photos[(index + 1) % album.photos.length];
  return next ? selectAlbumPhoto(album, next.id) : album;
}

export function scheduleAlbumRotation(album: AlbumSnapshot, paused: boolean, rotate: () => void): (() => void) | undefined {
  if (paused || !album.rotationEnabled || album.photos.length < 2) return;
  const timer = setTimeout(rotate, album.intervalMinutes * 60_000);
  return () => clearTimeout(timer);
}

function openAlbum(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(PHOTOS, { keyPath: "id" });
      request.result.createObjectStore(SETTINGS);
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => {
      request.onsuccess = () => request.result.close();
      reject(new Error("相册正在由另一个窗口初始化"));
    };
  });
}

function snapshot(photos: AlbumPhotoRecord[], saved: AlbumPreferences | undefined): AlbumSnapshot {
  const ordered = photos.sort((left, right) => left.order - right.order);
  const currentPhotoId = ordered.find((photo) => photo.id === saved?.currentPhotoId)?.id ?? ordered[0]?.id ?? null;
  const interval = saved?.intervalMinutes ?? DEFAULT_INTERVAL_MINUTES;
  return {
    photos: ordered, currentPhotoId,
    intervalMinutes: validInterval(interval) ? interval : DEFAULT_INTERVAL_MINUTES,
    rotationEnabled: typeof saved?.rotationEnabled === "boolean" ? saved.rotationEnabled : true,
  };
}

function storeChanges(tx: IDBTransaction, before: AlbumSnapshot, after: AlbumSnapshot): void {
  if (before === after) return;
  if (before.photos !== after.photos) {
    const store = tx.objectStore(PHOTOS);
    const previous = new Map(before.photos.map((photo) => [photo.id, photo]));
    for (const photo of after.photos) {
      if (previous.get(photo.id) !== photo) store.put(photo);
      previous.delete(photo.id);
    }
    for (const id of previous.keys()) store.delete(id);
  }
  const { currentPhotoId, intervalMinutes, rotationEnabled } = after;
  if (currentPhotoId !== before.currentPhotoId || intervalMinutes !== before.intervalMinutes
      || rotationEnabled !== before.rotationEnabled) {
    tx.objectStore(SETTINGS).put({ currentPhotoId, intervalMinutes, rotationEnabled }, PREFERENCES);
  }
}

/** Read both stores in one transaction. Settings-only changes leave photo blobs untouched. */
async function transactAlbum(update?: AlbumUpdate): Promise<AlbumSnapshot> {
  const db = await openAlbum();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction([PHOTOS, SETTINGS], update ? "readwrite" : "readonly");
      let result = EMPTY_ALBUM;
      let error: unknown;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(error ?? tx.error ?? new Error("相册存储事务已中止"));
      const photos = tx.objectStore(PHOTOS).getAll();
      const prefs = tx.objectStore(SETTINGS).get(PREFERENCES);
      // Requests in one transaction fire in order. Apply writes in the second request's handler
      // so this also works when the browser makes the transaction inactive between tasks.
      prefs.onsuccess = () => {
        try {
          const before = snapshot(photos.result as AlbumPhotoRecord[], prefs.result as AlbumPreferences | undefined);
          result = update ? update(before) : before;
          if (update) storeChanges(tx, before, result);
        } catch (cause) {
          error = cause;
          tx.abort();
        }
      };
    });
  } finally {
    db.close();
  }
}

export function loadAlbum(): Promise<AlbumSnapshot> {
  return transactAlbum();
}

export function updateAlbum(update: AlbumUpdate): Promise<AlbumSnapshot> {
  return transactAlbum(update);
}
