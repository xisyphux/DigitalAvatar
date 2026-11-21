import { useEffect, useRef, useState, type CSSProperties } from "react";
import { createPaintingCompositor } from "../lib/paintingCompositor.js";
import type { PaintingLayers, PortraitOverlay } from "../lib/portraitCrop.js";
import { paintingPose, type PortraitMotionCue } from "../lib/portraitMotion.js";

interface Props {
  image: HTMLImageElement;
  video: HTMLVideoElement;
  layers: PaintingLayers;
  overlay: PortraitOverlay;
  style: CSSProperties;
  speaking: boolean;
  cue: PortraitMotionCue | null;
  onUnavailable?(): void;
}

export function PaintingMotionLayer({ image, video, layers, overlay, style, speaking, cue, onUnavailable }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const unavailable = useRef(onUnavailable);
  const consumedCue = useRef<number>(0);
  const [compositor, setCompositor] = useState<ReturnType<typeof createPaintingCompositor> | null>(null);
  const [startedCue, setStartedCue] = useState<PortraitMotionCue | null>(null);

  useEffect(() => {
    unavailable.current = onUnavailable;
  }, [onUnavailable]);

  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const atlas = new Image();
    let disposed = false;
    let renderer: ReturnType<typeof createPaintingCompositor> | undefined;
    const lost = (event: Event) => {
      event.preventDefault();
      unavailable.current?.();
    };
    element.addEventListener("webglcontextlost", lost);
    atlas.src = `data:image/png;base64,${layers.atlas}`;
    void atlas.decode().then(() => {
      if (disposed) return;
      renderer = createPaintingCompositor(element, image, atlas, layers, overlay);
      setCompositor(renderer);
    }).catch(() => {
      if (!disposed) unavailable.current?.();
    });
    return () => {
      disposed = true;
      element.removeEventListener("webglcontextlost", lost);
      renderer?.close();
      setCompositor(null);
    };
  }, [image, layers, overlay]);

  useEffect(() => {
    if (!cue) {
      setStartedCue(null);
      return;
    }
    if (!compositor || !speaking || cue.id === consumedCue.current) return;
    consumedCue.current = cue.id;
    if (Date.now() - cue.createdAtMs <= 7000) setStartedCue(cue);
  }, [compositor, cue, speaking]);

  useEffect(() => {
    const element = canvas.current;
    if (!element || !compositor || !startedCue || startedCue !== cue) return;

    let handle = 0;
    const start = performance.now() + 90;
    const frame = (now: number) => {
      const motion = paintingPose(startedCue.gesture, now - start);
      if (!motion) {
        element.style.visibility = "hidden";
        return;
      }
      try {
        if (now >= start && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
          compositor.draw(video, motion);
          element.style.visibility = "visible";
        }
      } catch {
        element.style.visibility = "hidden";
        unavailable.current?.();
        return;
      }
      handle = requestAnimationFrame(frame);
    };
    handle = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(handle);
      element.style.visibility = "hidden";
    };
  }, [compositor, cue, startedCue, video]);

  return <canvas ref={canvas} className="album-motion-layer" aria-hidden="true"
    style={{ ...style, position: "absolute", visibility: "hidden", pointerEvents: "none" }} />;
}
