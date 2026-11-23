import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  advanceAlbum,
  appendAlbumPhotos,
  EMPTY_ALBUM,
  loadAlbum,
  prepareAlbumPhotos,
  removeAlbumPhoto,
  scheduleAlbumRotation,
  selectAlbumPhoto,
  setAlbumInterval,
  setAlbumPortraitMode,
  setAlbumPaintingMotion,
  setAlbumPhotoInteractive,
  setAlbumPortraitCrop,
  setAlbumVoice,
  updateAlbum,
  type AlbumPhotoRecord,
  type AlbumPortraitMode,
  type AlbumSnapshot,
  type AlbumUpdate,
} from "../lib/album.js";
import type { PortraitCrop } from "../lib/portraitCrop.js";
import type { VoiceSettings } from "../lib/voices.js";

export interface AlbumPhoto extends Omit<AlbumPhotoRecord, "order"> {
  readonly url: string;
}

function storageError(action: string, error: unknown): string {
  if (error instanceof DOMException && error.name === "QuotaExceededError") return "设备的本地存储空间不足";
  const detail = error instanceof Error ? error.message : String(error);
  return `${action}：${detail}`;
}

function usePhotoUrls(photos: readonly AlbumPhotoRecord[]): ReadonlyMap<string, string> {
  const urls = useRef(new Map<string, string>());
  const [visible, setVisible] = useState<ReadonlyMap<string, string>>(() => new Map());

  useEffect(() => {
    let changed = false;
    const photoIds = new Set(photos.map((photo) => photo.id));
    for (const [id, url] of urls.current) {
      if (photoIds.has(id)) continue;
      URL.revokeObjectURL(url);
      urls.current.delete(id);
      changed = true;
    }
    for (const photo of photos) {
      if (urls.current.has(photo.id)) continue;
      urls.current.set(photo.id, URL.createObjectURL(photo.blob));
      changed = true;
    }
    if (changed) setVisible(new Map(urls.current));
  }, [photos]);

  useEffect(() => {
    const ownedUrls = urls.current;
    return () => {
      for (const url of ownedUrls.values()) URL.revokeObjectURL(url);
      ownedUrls.clear();
    };
  }, []);

  return visible;
}

export function useAlbum({ paused }: { paused: boolean }) {
  const [album, setAlbum] = useState(EMPTY_ALBUM);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(false);
  const pausedRef = useRef(paused);
  const jobs = useRef(Promise.resolve());
  const urls = usePhotoUrls(album.photos);

  useLayoutEffect(() => {
    pausedRef.current = paused;
  }, [paused]);

  useEffect(() => {
    mounted.current = true;
    let cancelled = false;
    jobs.current = loadAlbum().then((loaded) => {
      if (!cancelled) setAlbum(loaded);
    }, (cause: unknown) => {
      if (!cancelled) setError(storageError("读取本地相册失败", cause));
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => {
      cancelled = true;
      mounted.current = false;
    };
  }, []);

  const apply = useCallback((operation: () => Promise<AlbumSnapshot>) => {
    const result = jobs.current.then(async () => {
      try {
        const saved = await operation();
        if (mounted.current) {
          setAlbum(saved);
          setError(null);
        }
        return true;
      } catch (cause) {
        if (mounted.current) setError(storageError("更新本地相册失败", cause));
        return false;
      }
    });
    jobs.current = result.then(() => undefined);
    return result;
  }, []);

  const change = useCallback((update: AlbumUpdate) => apply(() => updateAlbum(update)), [apply]);

  useEffect(() => scheduleAlbumRotation(album, paused, () => {
    void change((latest) => {
      if (pausedRef.current || !latest.rotationEnabled || latest.photos.length < 2
          || latest.currentPhotoId !== album.currentPhotoId || latest.intervalMinutes !== album.intervalMinutes) {
        return latest;
      }
      return advanceAlbum(latest);
    });
  }), [album.currentPhotoId, album.intervalMinutes, album.photos.length, album.rotationEnabled, change, paused]);

  const photos = album.photos.flatMap<AlbumPhoto>(({ order: _order, ...photo }) => {
    const url = urls.get(photo.id);
    return url ? [{ ...photo, url }] : [];
  });

  return {
    photos,
    currentPhoto: photos.find((photo) => photo.id === album.currentPhotoId) ?? null,
    intervalMinutes: album.intervalMinutes,
    rotationEnabled: album.rotationEnabled,
    loading,
    error,
    addPhotos: (files: readonly File[]) => apply(async () => {
      const additions = await prepareAlbumPhotos(files);
      return updateAlbum((latest) => appendAlbumPhotos(latest, additions));
    }),
    removePhoto: (id: string) => change((latest) => removeAlbumPhoto(latest, id)),
    selectPhoto: (id: string) => change((latest) => selectAlbumPhoto(latest, id)),
    setInteractive: (id: string, interactive: boolean) =>
      change((latest) => setAlbumPhotoInteractive(latest, id, interactive)),
    setPortraitMode: (id: string, mode: AlbumPortraitMode, motion?: boolean) =>
      change((latest) => setAlbumPortraitMode(latest, id, mode, motion)),
    setPaintingMotion: (id: string, enabled: boolean) =>
      change((latest) => setAlbumPaintingMotion(latest, id, enabled)),
    setPortraitCrop: (id: string, crop?: PortraitCrop) => change((latest) => setAlbumPortraitCrop(latest, id, crop)),
    setVoice: (id: string, voice: VoiceSettings) => change((latest) => setAlbumVoice(latest, id, voice)),
    setIntervalMinutes: (minutes: number) => change((latest) => setAlbumInterval(latest, minutes)),
    setRotationEnabled: (rotationEnabled: boolean) => change((latest) =>
      latest.rotationEnabled === rotationEnabled ? latest : { ...latest, rotationEnabled }),
  };
}
