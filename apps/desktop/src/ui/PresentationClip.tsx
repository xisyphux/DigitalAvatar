import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { DesktopPresentationApi } from "../../electron/api.js";
import { selectAudioOutput } from "../lib/audioRouting.js";
import type { PresentationVideoCue, PresentationVideoStatus } from "../lib/sessionController.js";

interface Props {
  cue: PresentationVideoCue;
  openVideo: DesktopPresentationApi["openVideo"] | undefined;
  closeVideo: DesktopPresentationApi["closeVideo"] | undefined;
  audioOutputDeviceId?: string | null;
  onStatus(id: string, status: PresentationVideoStatus): void;
}

const START_TIMEOUT_MS = 12_000;

export function PresentationClip({ cue, openVideo, closeVideo, audioOutputDeviceId, onStatus }: Props) {
  const [url, setUrl] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [awaitingGesture, setAwaitingGesture] = useState(false);
  const element = useRef<HTMLVideoElement | null>(null);
  const events = useRef<{
    finish(status: PresentationVideoStatus): void; playing(): void; awaitGesture(): void;
  } | null>(null);
  const { id, path, audio } = cue;

  useLayoutEffect(() => {
    let cancelled = false;
    let finished = false;
    let lease: string | null = null;
    setUrl(null);
    setPlaying(false);
    setAwaitingGesture(false);
    const release = (value: string) => void closeVideo?.(value).catch(() => undefined);
    const releaseLease = () => {
      if (!lease) return;
      release(lease);
      lease = null;
    };
    const finish = (status: PresentationVideoStatus) => {
      if (cancelled || finished) return;
      finished = true;
      clearTimeout(timeout);
      element.current?.pause();
      setUrl(null);
      releaseLease();
      onStatus(id, status);
    };
    const timeout = setTimeout(() => finish("error"), START_TIMEOUT_MS);
    events.current = {
      finish,
      playing: () => {
        clearTimeout(timeout);
        setAwaitingGesture(false);
        setPlaying(true);
      },
      awaitGesture: () => {
        if (!cancelled && !finished) setAwaitingGesture(true);
      },
    };
    // Give a cancelled render (including React's dev StrictMode probe) a chance to tear down before opening a file.
    void Promise.resolve().then(async () => {
      if (cancelled) return;
      if (!path || !openVideo || !closeVideo) {
        finish("error");
        return;
      }
      const value = await openVideo(path);
      if (cancelled || finished) {
        release(value);
        return;
      }
      lease = value;
      setUrl(value);
    }).catch(() => finish("error"));
    return () => {
      cancelled = true;
      clearTimeout(timeout);
      events.current = null;
      element.current?.pause();
      releaseLease();
    };
  }, [id, path, openVideo, closeVideo, onStatus]);

  useEffect(() => {
    const lifecycle = events.current;
    const video = element.current;
    if (!url || !video) return;
    let cancelled = false;
    const play = async () => {
      if (audio && audioOutputDeviceId) await selectAudioOutput(video, audioOutputDeviceId);
      if (!cancelled && events.current === lifecycle) await video.play();
    };
    void play().catch((error: unknown) => {
      if (cancelled) return;
      if (audio && error instanceof DOMException && error.name === "NotAllowedError") lifecycle?.awaitGesture();
      else lifecycle?.finish("error");
    });
    return () => { cancelled = true; };
  }, [url, audio, audioOutputDeviceId]);

  if (!url) return null;
  return (
    <>
      <video className={`presentation-clip${playing ? " visible" : ""}`} ref={element} src={url}
        aria-label="本地演示视频" data-video-id={id} muted={!audio} playsInline onPlaying={() => events.current?.playing()}
        onEnded={() => events.current?.finish("ended")} onError={() => events.current?.finish("error")} />
      {awaitingGesture && <button type="button" className="presentation-clip-play" onClick={() => {
        const lifecycle = events.current;
        void element.current?.play().catch(() => lifecycle?.finish("error"));
      }}>播放有声视频</button>}
    </>
  );
}
