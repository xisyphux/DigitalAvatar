import { useEffect, useRef } from "react";
import { selectAudioOutput } from "../lib/audioRouting.js";

interface Props {
  stream: MediaStream | null;
  muted?: boolean;
  mirrored?: boolean;
  className?: string;
  placeholder?: string;
  audioOutputDeviceId?: string | null;
  onAudioOutputError?(message: string): void;
  /** Receives the underlying video element (e.g. for playout diagnostics). */
  onVideoElement?: (el: HTMLVideoElement | null) => void;
}

export function MediaView({ stream, muted = false, mirrored = false, className, placeholder, onVideoElement,
  audioOutputDeviceId, onAudioOutputError }: Props) {
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (!onVideoElement) return;
    onVideoElement(ref.current);
    return () => onVideoElement(null);
  }, [onVideoElement, audioOutputDeviceId]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (!audioOutputDeviceId || !stream) {
      el.srcObject = stream;
      if (stream) void el.play().catch(() => undefined);
      return;
    }
    // Attach only once the output is selected. Even a delayed or rejected selection cannot play on the default sink.
    let cancelled = false;
    void selectAudioOutput(el, audioOutputDeviceId).then(() => {
      if (cancelled) return;
      el.srcObject = stream;
      return el.play();
    }).catch((err: unknown) => {
      if (!cancelled) onAudioOutputError?.(err instanceof Error ? err.message : "数字人输出播放失败。");
    });
    return () => {
      cancelled = true;
      el.srcObject = null;
    };
  }, [stream, audioOutputDeviceId, onAudioOutputError]);
  return (
    <div className={`media ${className ?? ""}`}>
      <video key={audioOutputDeviceId ?? "default"} ref={ref} autoPlay={!audioOutputDeviceId} playsInline muted={muted}
        className={mirrored ? "mirrored" : undefined} />
      {!stream && placeholder && <div className="media-placeholder">{placeholder}</div>}
    </div>
  );
}
