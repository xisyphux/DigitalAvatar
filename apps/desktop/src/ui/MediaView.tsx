import { useEffect, useRef } from "react";

interface Props {
  stream: MediaStream | null;
  muted?: boolean;
  mirrored?: boolean;
  className?: string;
  placeholder?: string;
  /** Receives the underlying video element (e.g. for playout diagnostics). */
  onVideoElement?: (el: HTMLVideoElement | null) => void;
}

export function MediaView({ stream, muted = false, mirrored = false, className, placeholder, onVideoElement }: Props) {
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (!onVideoElement) return;
    onVideoElement(ref.current);
    return () => onVideoElement(null);
  }, [onVideoElement]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.srcObject = stream;
    if (stream) void el.play().catch(() => undefined);
  }, [stream]);
  return (
    <div className={`media ${className ?? ""}`}>
      <video ref={ref} autoPlay playsInline muted={muted} className={mirrored ? "mirrored" : undefined} />
      {!stream && placeholder && <div className="media-placeholder">{placeholder}</div>}
    </div>
  );
}
