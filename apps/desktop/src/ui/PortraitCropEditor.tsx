import { useEffect, useRef, useState } from "react";
import { DEFAULT_PORTRAIT_CROP, MIN_PORTRAIT_CROP_SIZE, portraitRegion, validPortraitCrop, type PortraitCrop } from "../lib/portraitCrop.js";
import { Group, Row, Sheet } from "./Sheet.js";
import type { AlbumPhoto } from "./useAlbum.js";

interface Props {
  photo: AlbumPhoto;
  disabled: boolean;
  storageError: string | null;
  onSave(crop?: PortraitCrop): Promise<boolean>;
  onClose(): void;
}

const PREVIEW_SIZE = 512;

export function PortraitCropEditor({ photo, disabled, storageError, onSave, onClose }: Props) {
  const [crop, setCrop] = useState(() => photo.portraitCrop && validPortraitCrop(photo.portraitCrop)
    ? photo.portraitCrop : DEFAULT_PORTRAIT_CROP);
  const [bitmap, setBitmap] = useState<ImageBitmap | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);
  const preview = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    let disposed = false;
    let loaded: ImageBitmap | undefined;
    void createImageBitmap(photo.blob).then((image) => {
      if (disposed) image.close();
      else {
        loaded = image;
        setBitmap(image);
      }
    }, () => {
      if (!disposed) setLoadError(true);
    });
    return () => {
      disposed = true;
      loaded?.close();
    };
  }, [photo.blob]);

  const region = bitmap ? portraitRegion(bitmap.width, bitmap.height, crop) : null;
  useEffect(() => {
    if (!bitmap) return;
    const context = preview.current?.getContext("2d");
    if (!context) return;
    const { x, y, width, height } = portraitRegion(bitmap.width, bitmap.height, crop);
    context.fillStyle = "#fff";
    context.fillRect(0, 0, PREVIEW_SIZE, PREVIEW_SIZE);
    context.drawImage(bitmap, x, y, width, height, 0, 0, PREVIEW_SIZE, PREVIEW_SIZE);
  }, [bitmap, crop]);

  const locked = disabled || saving;
  const set = (key: keyof PortraitCrop, value: number) => setCrop((current) => ({ ...current, [key]: value }));
  const save = async (value?: PortraitCrop) => {
    setSaving(true);
    if (!await onSave(value)) setSaving(false);
  };

  return (
    <Sheet
      title="通话取景"
      onClose={onClose}
      footer={
        <div className="album-footer portrait-crop-actions">
          <button type="button" className="album-button" disabled={locked || !photo.portraitCrop} onClick={() => void save()}>
            恢复自动取景
          </button>
          <button type="button" className="album-button" disabled={locked || !bitmap} onClick={() => void save(crop)}>
            保存取景
          </button>
        </div>
      }
    >
      <p className="album-help">把要动的人脸和周围头部放进方框。方框用于定位人脸，通话仍显示完整照片。</p>
      {loadError && <p className="form-error" role="alert">无法预览这张照片</p>}
      {storageError && <p className="form-error" role="alert">{storageError}</p>}
      {bitmap && region && (
        <>
          <canvas ref={preview} className="portrait-crop-preview" width={PREVIEW_SIZE} height={PREVIEW_SIZE}
            role="img" aria-label={`${photo.name}的方形通话取景预览`} />
          <Group>
            <Row label="取景范围" htmlFor="portrait-size">
              <input id="portrait-size" type="range" min={MIN_PORTRAIT_CROP_SIZE} max={1} step={0.01}
                value={crop.size} aria-valuetext={`${Math.round(crop.size * 100)}%`} disabled={locked}
                onChange={(event) => set("size", event.currentTarget.valueAsNumber)} />
            </Row>
            <Row label="左右位置" htmlFor="portrait-x">
              <input id="portrait-x" type="range" min={0} max={1} step={0.01} value={crop.x}
                aria-valuetext={`${Math.round(crop.x * 100)}%`} disabled={locked || region.width >= bitmap.width}
                onChange={(event) => set("x", event.currentTarget.valueAsNumber)} />
            </Row>
            <Row label="上下位置" htmlFor="portrait-y">
              <input id="portrait-y" type="range" min={0} max={1} step={0.01} value={crop.y}
                aria-valuetext={`${Math.round(crop.y * 100)}%`} disabled={locked || region.height >= bitmap.height}
                onChange={(event) => set("y", event.currentTarget.valueAsNumber)} />
            </Row>
          </Group>
        </>
      )}
    </Sheet>
  );
}
