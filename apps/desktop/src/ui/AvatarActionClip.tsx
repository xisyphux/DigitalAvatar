import { useEffect, useLayoutEffect, useRef, useState } from "react";

const MAX_BYTES = 50 * 1024 * 1024;
const MAX_SECONDS = 10;
const MAX_SIDE = 1920;

async function isMp4(file: File): Promise<boolean> {
  if (!/\.mp4$/i.test(file.name) || file.size < 16 || file.size > MAX_BYTES) return false;
  const header = new Uint8Array(await file.slice(0, 8).arrayBuffer());
  return header[4] === 0x66 && header[5] === 0x74 && header[6] === 0x79 && header[7] === 0x70;
}

interface Props {
  file: File;
  available: boolean;
}

export function AvatarActionClip({ file, available }: Props) {
  const video = useRef<HTMLVideoElement>(null);
  const requested = useRef<symbol | null>(null);
  const [url, setUrl] = useState<string>();
  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");

  const stop = () => {
    requested.current = null;
    video.current?.pause();
    setPlaying(false);
  };

  useEffect(() => {
    let disposed = false;
    let objectUrl: string | undefined;
    void isMp4(file).then((valid) => {
      if (disposed) return;
      if (!valid) {
        setError("请选择 50 MiB 以内的 MP4 片段。");
        return;
      }
      objectUrl = URL.createObjectURL(file);
      setUrl(objectUrl);
    }).catch(() => {
      if (!disposed) setError("无法读取动作片段。");
    });
    return () => {
      disposed = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file]);

  useLayoutEffect(() => {
    if (!available) stop();
  }, [available]);

  return (
    <>
      {url && !error && (
        <video
          ref={video}
          src={url}
          className="avatar-action-video"
          data-visible={available && playing}
          aria-hidden="true"
          preload="metadata"
          muted
          playsInline
          onLoadedMetadata={({ currentTarget: clip }) => {
            if (!Number.isFinite(clip.duration) || clip.duration <= 0 || clip.duration > MAX_SECONDS ||
              !clip.videoWidth || !clip.videoHeight || Math.max(clip.videoWidth, clip.videoHeight) > MAX_SIDE) {
              stop();
              setError("动作片段须为 10 秒以内的视频，最长边不超过 1920 像素。");
              return;
            }
            setReady(true);
          }}
          onPlaying={() => {
            if (available && requested.current) setPlaying(true);
            else stop();
          }}
          onWaiting={() => setPlaying(false)}
          onPause={({ currentTarget }) => {
            if (currentTarget.paused) stop();
          }}
          onEnded={stop}
          onError={() => {
            stop();
            setError("无法播放动作片段，请尝试 H.264 编码的 MP4。");
          }}
        />
      )}
      <div className="avatar-action-control">
        {error ? <span role="status">{error}</span> : (
          <button
            type="button"
            className="album-button"
            disabled={!available || !ready}
            onClick={() => {
              const clip = video.current;
              if (!available || !ready || !clip) return;
              if (requested.current) {
                stop();
                return;
              }
              const attempt = Symbol();
              requested.current = attempt;
              clip.currentTime = 0;
              void clip.play().catch(() => {
                if (requested.current !== attempt || video.current !== clip) return;
                stop();
                setError("无法播放动作片段。");
              });
            }}
          >
            {playing ? "返回对话画面" : "播放动作片段"}
          </button>
        )}
      </div>
    </>
  );
}
