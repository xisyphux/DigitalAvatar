import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AV_SPEECH_RMS } from "../lib/avSync.js";
import type { PortraitOverlay, PortraitRenderer, WholePortraitOverlay } from "../lib/portraitCrop.js";
import { fitAlbumPhoto, paintingSceneMask, portraitSceneMask } from "../lib/portraitLayout.js";
import type { PortraitMotionCue } from "../lib/portraitMotion.js";
import { AvatarActionClip } from "./AvatarActionClip.js";
import { MediaView } from "./MediaView.js";
import { PaintingMotionLayer } from "./PaintingMotionLayer.js";

const SPEECH_HOLD_MS = 240;
const SPEECH_SAMPLE_MS = 25;

/** Tap received audio without changing playback. Keep lip video available when Web Audio fails. */
function useAvatarAudioActivity(stream: MediaStream | null) {
  type Activity = "quiet" | "speaking" | "unavailable";
  const [speech, setSpeech] = useState<{ stream: MediaStream; activity: Activity } | null>(null);
  useEffect(() => {
    if (!stream) return;
    let context: AudioContext | undefined;
    let source: MediaStreamAudioSourceNode | undefined;
    let timer: number | undefined;
    let started = false;

    const attach = () => {
      if (started || !stream.getAudioTracks().length) return;
      started = true;
      try {
        const audio = new AudioContext();
        context = audio;
        const analyser = audio.createAnalyser();
        analyser.fftSize = 1024;
        const samples = new Float32Array(analyser.fftSize);
        source = audio.createMediaStreamSource(stream);
        source.connect(analyser);
        void audio.resume().catch(() => undefined);
        const startedAt = performance.now();
        let lastSpeech = -Infinity;
        let previous: Activity | undefined;
        timer = window.setInterval(() => {
          const now = performance.now();
          const running = audio.state === "running";
          if (running) {
            analyser.getFloatTimeDomainData(samples);
            let energy = 0;
            for (const sample of samples) energy += sample * sample;
            if (energy > AV_SPEECH_RMS ** 2 * samples.length) lastSpeech = now;
          }
          // If Web Audio is unavailable, leave the face layer available to the playing video.
          const audible = running && now - lastSpeech < SPEECH_HOLD_MS;
          const ready = running && now - startedAt >= SPEECH_HOLD_MS &&
            stream.getAudioTracks().some((track) => track.readyState === "live" && !track.muted && track.enabled);
          const fallback = !running && now - startedAt > 1000;
          const next = audible ? "speaking" : ready ? "quiet" : fallback ? "unavailable" : undefined;
          if (next === previous) return;
          previous = next;
          setSpeech(next ? { stream, activity: next } : null);
        }, SPEECH_SAMPLE_MS);
      } catch {
        setSpeech({ stream, activity: "unavailable" });
      }
    };
    stream.addEventListener("addtrack", attach);
    attach();
    return () => {
      stream.removeEventListener("addtrack", attach);
      window.clearInterval(timer);
      source?.disconnect();
      void context?.close().catch(() => undefined);
    };
  }, [stream]);
  return speech?.stream === stream ? speech.activity : null;
}

interface Props {
  photo: { name: string; url: string };
  stream: MediaStream | null;
  overlay: PortraitOverlay | WholePortraitOverlay | null | undefined;
  renderer?: PortraitRenderer;
  actionClip?: File;
  actionClipAvailable?: boolean;
  motionCue?: PortraitMotionCue | null;
  onLayerUnavailable?(): void;
  audioOutputDeviceId?: string | null;
  onAudioOutputError?(message: string): void;
  onVideoElement(el: HTMLVideoElement | null): void;
}

export function AlbumPhotoStage({
  photo, stream, overlay, renderer, actionClip, actionClipAvailable, motionCue = null, onLayerUnavailable, onVideoElement,
  audioOutputDeviceId, onAudioOutputError,
}: Props) {
  const stage = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const [photoSize, setPhotoSize] = useState<{ url: string; width: number; height: number } | null>(null);
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 });
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const [readyStream, setReadyStream] = useState<MediaStream | null>(null);
  const handleVideo = useCallback((el: HTMLVideoElement | null) => {
    setVideo(el);
    onVideoElement(el);
  }, [onVideoElement]);
  const readPhotoSize = useCallback(() => {
    const el = image.current;
    if (el?.complete && el.naturalWidth > 0) {
      setPhotoSize({ url: photo.url, width: el.naturalWidth, height: el.naturalHeight });
    }
  }, [photo.url]);

  useLayoutEffect(() => {
    const el = stage.current;
    if (!el) return;
    const measure = () => setStageSize({ width: el.clientWidth, height: el.clientHeight });
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    measure();
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(readPhotoSize, [readPhotoSize]);

  useEffect(() => {
    if (!stream || !video) return;
    const markReady = () => {
      if (video.srcObject === stream && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && video.videoWidth > 0) {
        setReadyStream(stream);
      }
    };
    video.addEventListener("loadeddata", markReady);
    video.addEventListener("playing", markReady);
    markReady();
    return () => {
      video.removeEventListener("loadeddata", markReady);
      video.removeEventListener("playing", markReady);
    };
  }, [stream, video]);

  const source = overlay?.source;
  const wholeScene = renderer === "whole_scene" && overlay != null && !("face" in overlay);
  const faceOverlay = overlay && "face" in overlay ? overlay : undefined;
  const maskImage = useMemo(() => {
    if (!faceOverlay || !photoSize || photoSize.url !== photo.url) return undefined;
    if (renderer) {
      return faceOverlay.regions && paintingSceneMask(faceOverlay.regions, photoSize);
    }
    return portraitSceneMask(faceOverlay.face);
  }, [faceOverlay, photoSize, photo.url, renderer]);
  const action = wholeScene ? actionClip : undefined;
  const speech = useAvatarAudioActivity(source && (maskImage || action) ? stream : null);
  const bounds = photoSize?.url === photo.url ? fitAlbumPhoto(stageSize, photoSize) : null;
  const showScene = Boolean(bounds && source && stream && readyStream === stream &&
    (wholeScene || (maskImage && (speech === "speaking" || speech === "unavailable"))));
  return (
    <div className="album-photo-stage" ref={stage}>
      <img ref={image} className="album-stage-photo" src={photo.url} alt={photo.name} draggable={false}
        onLoad={readPhotoSize} style={bounds ? {
          left: bounds.x, top: bounds.y, width: bounds.width, height: bounds.height,
        } : { visibility: "hidden" }} />
      <div className="album-scene-layer" data-visible={showScene} aria-hidden="true" style={bounds && source && (wholeScene || maskImage) ? {
        left: bounds.x, top: bounds.y, width: bounds.width, height: bounds.height,
        maskImage,
      } : undefined}>
        <div className="album-scene-video" style={source ? {
          left: `${-100 * source.x / source.width}%`,
          top: `${-100 * source.y / source.height}%`,
          width: `${100 / source.width}%`,
          height: `${100 / source.height}%`,
        } : undefined}>
          <MediaView stream={stream} className="avatar" onVideoElement={handleVideo}
            audioOutputDeviceId={audioOutputDeviceId} onAudioOutputError={onAudioOutputError} />
        </div>
      </div>
      {renderer === "painting_layers" && bounds && faceOverlay?.layers && image.current && video && readyStream === stream && (
        <PaintingMotionLayer image={image.current} video={video} overlay={faceOverlay} layers={faceOverlay.layers}
          style={{ left: bounds.x, top: bounds.y, width: bounds.width, height: bounds.height }}
          speaking={showScene && speech === "speaking"} cue={motionCue} onUnavailable={onLayerUnavailable} />
      )}
      {action && <AvatarActionClip file={action} available={Boolean(actionClipAvailable && showScene && speech === "quiet")} />}
    </div>
  );
}
