import { ImagePlus, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { ALBUM_ACCEPT, albumPortraitMode, MAX_INTERVAL_MINUTES, MIN_INTERVAL_MINUTES } from "../lib/album.js";
import { Group, Row, Sheet, Toggle } from "./Sheet.js";
import { PortraitCropEditor } from "./PortraitCropEditor.js";
import type { useAlbum } from "./useAlbum.js";

interface Props {
  album: ReturnType<typeof useAlbum>;
  locked: boolean;
  onStartDefault(): void;
  onClose(): void;
}

export function AlbumSheet({ album, locked, onStartDefault, onClose }: Props) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const disabled = locked || album.loading;
  const editingPhoto = album.photos.find((photo) => photo.id === editing);
  if (editingPhoto) {
    return (
      <PortraitCropEditor
        key={editingPhoto.id}
        photo={editingPhoto}
        disabled={disabled}
        storageError={album.error}
        onSave={async (crop) => {
          const saved = await album.setPortraitCrop(editingPhoto.id, crop);
          if (saved) setEditing(null);
          return saved;
        }}
        onClose={() => setEditing(null)}
      />
    );
  }
  return (
    <Sheet
      title="相册"
      className="album-sheet"
      onClose={onClose}
      footer={album.photos.length > 0 && (
        <div className="album-footer">
          <button type="button" className="album-button" disabled={disabled} onClick={onStartDefault}>
            与服务器默认数字人对话
          </button>
        </div>
      )}
    >
      <div className="album-toolbar">
        <button type="button" className="album-button" disabled={disabled} onClick={() => fileInput.current?.click()}>
          <ImagePlus size={17} aria-hidden="true" />
          添加照片
        </button>
        <input
          type="file"
          ref={fileInput}
          accept={ALBUM_ACCEPT}
          multiple
          hidden
          onChange={(event) => {
            const { currentTarget } = event;
            const files = Array.from(currentTarget.files ?? []);
            currentTarget.value = "";
            if (files.length) void album.addPhotos(files);
          }}
        />
      </div>
      <p className="album-help">
        {locked ? "通话期间暂停轮播和相册编辑。" : "点击缩略图切换主画面。照片保存在本机，开始照片会话前会询问是否上传。"}
      </p>
      {album.error && <p className="form-error" role="alert">{album.error}</p>}
      {album.loading && <p className="album-help" role="status">正在读取相册…</p>}
      <ul className="album-grid" aria-label="照片">
        {album.photos.map((photo) => (
          <li key={photo.id} className="album-card">
            <button
              type="button"
              className="album-thumbnail"
              aria-pressed={photo.id === album.currentPhoto?.id}
              disabled={disabled}
              onClick={() => void album.selectPhoto(photo.id)}
              title={photo.name}
            >
              <img src={photo.url} alt="" loading="lazy" draggable={false} />
              <span>{photo.name}</span>
            </button>
            <div className="album-card-controls">
              <label className="album-role">
                <span>可对话角色</span>
                <input
                  type="checkbox"
                  role="switch"
                  className="switch"
                  aria-label={`${photo.name}可对话角色`}
                  checked={photo.interactive}
                  disabled={disabled}
                  onChange={(event) => void album.setInteractive(photo.id, event.currentTarget.checked)}
                />
              </label>
              <button
                type="button"
                className="icon-btn small album-remove"
                title="从相册移除"
                aria-label={`从相册移除 ${photo.name}`}
                disabled={disabled}
                onClick={() => void album.removePhoto(photo.id)}
              >
                <Trash2 size={14} aria-hidden="true" />
              </button>
            </div>
            {photo.interactive && (
              <div className="album-card-controls">
                <label className="album-role">
                  <span>渲染方式</span>
                  <select
                    className="album-renderer-select"
                    aria-label={`${photo.name}的渲染方式`}
                    value={albumPortraitMode(photo)}
                    disabled={disabled}
                    onChange={(event) => void album.setPortraitMode(
                      photo.id, event.currentTarget.value === "painting" ? "painting" : "whole_scene",
                    )}
                  >
                    <option value="whole_scene">整图渲染</option>
                    <option value="painting">画作口型</option>
                  </select>
                </label>
              </div>
            )}
            {photo.interactive && albumPortraitMode(photo) === "painting" && (
              <>
                <button
                  type="button"
                  className="album-button album-crop-button"
                  aria-label={`${photo.name}的人脸位置提示`}
                  disabled={disabled}
                  onClick={() => setEditing(photo.id)}
                >
                  {photo.portraitCrop ? "人脸位置提示 · 手动" : "人脸位置提示"}
                </button>
                <div className="album-card-controls">
                  <label className="album-role" title="识别可靠时让头发和披纱跟随头肩动作">
                    <span>分层头肩动作</span>
                    <input
                      type="checkbox"
                      role="switch"
                      className="switch"
                      aria-label={`${photo.name}的分层头肩动作`}
                      checked={photo.paintingMotion === true}
                      disabled={disabled}
                      onChange={(event) => void album.setPaintingMotion(photo.id, event.currentTarget.checked)}
                    />
                  </label>
                </div>
              </>
            )}
          </li>
        ))}
      </ul>
      <Group title="轮播">
        <Toggle
          label="自动轮播"
          checked={album.rotationEnabled}
          disabled={disabled}
          onChange={(enabled) => void album.setRotationEnabled(enabled)}
        />
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const value = new FormData(event.currentTarget).get("rotation-minutes");
            if (value !== null) void album.setIntervalMinutes(Number(value));
          }}
        >
          <Row label="间隔（分钟）" htmlFor="album-interval">
            <input
              id="album-interval"
              className="row-input"
              key={album.intervalMinutes}
              name="rotation-minutes"
              type="number"
              required
              min={MIN_INTERVAL_MINUTES}
              max={MAX_INTERVAL_MINUTES}
              step={1}
              defaultValue={album.intervalMinutes}
              disabled={disabled || !album.rotationEnabled}
            />
            <button type="submit" className="album-button" disabled={disabled || !album.rotationEnabled}>
              保存
            </button>
          </Row>
        </form>
      </Group>
    </Sheet>
  );
}
