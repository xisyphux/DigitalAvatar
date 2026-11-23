import { useEffect, useId, useRef, useState } from "react";
import {
  isVoiceId,
  pitchLabel,
  PITCH_RANGE,
  rateLabel,
  RATE_RANGE,
  voiceParams,
  VOICES,
  type VoiceParams,
  type VoiceSettings,
} from "../lib/voices.js";

interface Props {
  value: VoiceSettings;
  onChange(value: VoiceSettings): void;
  preview(voice: VoiceParams): Promise<Blob>;
}

type PreviewState = { kind: "idle" } | { kind: "loading" } | { kind: "playing" } | { kind: "error"; message: string };

/** Per-photo Edge TTS voice, speed and pitch, with a server-rendered sample sentence. */
export function VoiceOptions({ value, onChange, preview }: Props) {
  const [state, setState] = useState<PreviewState>({ kind: "idle" });
  const player = useRef<{ audio: HTMLAudioElement; url: string } | null>(null);
  const request = useRef(0);
  const voiceId = useId();
  const rateId = useId();
  const pitchId = useId();

  const stop = () => {
    const current = player.current;
    player.current = null;
    if (!current) return;
    current.audio.pause();
    URL.revokeObjectURL(current.url);
  };

  useEffect(() => () => {
    request.current += 1;
    stop();
  }, []);

  const change = (patch: Partial<VoiceSettings>) => {
    request.current += 1;
    stop();
    setState({ kind: "idle" });
    const next = { ...value, ...patch };
    onChange(next.voice === undefined ? { rate: next.rate, pitch: next.pitch } : next);
  };

  const play = async () => {
    const id = ++request.current;
    stop();
    setState({ kind: "loading" });
    try {
      const audio = await preview(voiceParams(value));
      if (id !== request.current) return;
      const url = URL.createObjectURL(audio);
      const element = new Audio(url);
      player.current = { audio: element, url };
      element.onended = () => {
        if (player.current?.audio !== element) return;
        stop();
        setState({ kind: "idle" });
      };
      await element.play();
      if (id === request.current) setState({ kind: "playing" });
    } catch (err) {
      if (id !== request.current) return;
      stop();
      setState({ kind: "error", message: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <fieldset className="portrait-renderer-options voice-options">
      <legend>声音</legend>
      <label htmlFor={voiceId} className="voice-row">
        <span>音色</span>
        <select
          id={voiceId}
          value={value.voice ?? ""}
          onChange={(event) => {
            const selected = event.currentTarget.value;
            change({ voice: isVoiceId(selected) ? selected : undefined });
          }}
        >
          <option value="">自动（人物用服务端默认，动物用活泼音色）</option>
          {VOICES.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>
      <label htmlFor={rateId} className="voice-row">
        <span>语速</span>
        <input
          id={rateId}
          type="range"
          {...RATE_RANGE}
          value={value.rate}
          onChange={(event) => change({ rate: event.currentTarget.valueAsNumber })}
        />
        <output htmlFor={rateId}>{rateLabel(value.rate)}</output>
      </label>
      <label htmlFor={pitchId} className="voice-row">
        <span>音高</span>
        <input
          id={pitchId}
          type="range"
          {...PITCH_RANGE}
          value={value.pitch}
          onChange={(event) => change({ pitch: event.currentTarget.valueAsNumber })}
        />
        <output htmlFor={pitchId}>{pitchLabel(value.pitch)}</output>
      </label>
      <div className="voice-preview">
        <button type="button" disabled={state.kind === "loading"} onClick={() => {
          if (state.kind === "playing") {
            request.current += 1;
            stop();
            setState({ kind: "idle" });
          } else {
            void play();
          }
        }}>
          {state.kind === "loading" ? "正在生成…" : state.kind === "playing" ? "停止试听" : "试听"}
        </button>
        {state.kind === "error" && <span role="alert">{state.message}</span>}
      </div>
    </fieldset>
  );
}
