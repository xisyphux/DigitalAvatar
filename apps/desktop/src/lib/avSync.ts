/**
 * Client-side A/V sync diagnostics (shown in the HUD only).
 *
 * Correlates a separate WebAudio tap of the received track with presented video frames. This is NOT
 * a speaker/display measurement: the tap does not share the media element's audio playout path.
 * Neither its AudioContext output latency nor getStats can calibrate that difference. A positive lag
 * means video is later than this track tap, not necessarily later than the sound the user hears.
 */

export interface TimedValue {
  /** `performance.now()` timebase, ms. */
  t: number;
  v: number;
}

export interface LagEstimate {
  lagMs: number;
  corr: number;
}

export interface MouthBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export const AV_BIN_MS = 20;
export const AV_WINDOW_MS = 8000;
export const AV_MAX_LAG_MS = 600;
export const AV_MIN_CORR = 0.3;
/** Audio RMS (float samples) above which a bin counts as speech. */
export const AV_SPEECH_RMS = 0.005;
/** Mouth region of the default LiteAvatar (890×1920 frames) as fractions of the frame. */
export const DEFAULT_MOUTH_BOX: MouthBox = { x0: 0.36, y0: 0.23, x1: 0.54, y1: 0.29 };

/** Averages samples into `binMs` bins over [t0, t1); empty bins repeat the previous value (video is 25 fps). */
export function binSeries(samples: readonly TimedValue[], t0: number, t1: number, binMs = AV_BIN_MS): number[] {
  const n = Math.max(0, Math.floor((t1 - t0) / binMs));
  const sums = new Array<number>(n).fill(0);
  const counts = new Array<number>(n).fill(0);
  for (const s of samples) {
    const i = Math.floor((s.t - t0) / binMs);
    if (i >= 0 && i < n) {
      sums[i] = (sums[i] ?? 0) + s.v;
      counts[i] = (counts[i] ?? 0) + 1;
    }
  }
  const out = new Array<number>(n).fill(0);
  let last: number | null = null;
  for (let i = 0; i < n; i++) {
    const count = counts[i] ?? 0;
    if (count > 0) last = (sums[i] ?? 0) / count;
    out[i] = last ?? 0;
  }
  return out;
}

/** Lag maximizing the normalized cross-correlation of `video` against `audio`; positive = video later. */
export function xcorrLag(
  audio: readonly number[],
  video: readonly number[],
  binMs = AV_BIN_MS,
  maxLagMs = AV_MAX_LAG_MS,
): LagEstimate | null {
  const n = Math.min(audio.length, video.length);
  const maxLag = Math.floor(maxLagMs / binMs);
  if (maxLag < 1 || n < maxLag * 4) return null;
  let bestLag = 0;
  let bestCorr = -Infinity;
  for (let lag = -maxLag; lag <= maxLag; lag++) {
    let sumA = 0, sumV = 0, sumAA = 0, sumVV = 0, sumAV = 0;
    let count = 0;
    for (let i = Math.max(0, -lag); i < Math.min(n, n - lag); i++) {
      const a = audio[i] ?? 0;
      const v = video[i + lag] ?? 0;
      sumA += a;
      sumV += v;
      sumAA += a * a;
      sumVV += v * v;
      sumAV += a * v;
      count++;
    }
    const varianceA = sumAA - sumA * sumA / count;
    const varianceV = sumVV - sumV * sumV / count;
    if (varianceA < 1e-12 || varianceV < 1e-12) continue;
    const corr = Math.max(-1, Math.min(1, (sumAV - sumA * sumV / count) / Math.sqrt(varianceA * varianceV)));
    if (corr > bestCorr) {
      bestCorr = corr;
      bestLag = lag;
    }
  }
  return Number.isFinite(bestCorr) ? { lagMs: bestLag * binMs, corr: bestCorr } : null;
}

function coversWindow(samples: readonly TimedValue[], t0: number, t1: number): boolean {
  const maxGapMs = 160;
  let previous = t0;
  for (const s of samples) {
    if (s.t < t0 || s.t > t1) continue;
    if (s.t - previous > maxGapMs) return false;
    previous = s.t;
  }
  return t1 - previous <= maxGapMs;
}

/** Estimates the A/V lag over [t0, t1), or null without enough speech or a clear correlation peak. */
export function estimateAvLag(
  audio: readonly TimedValue[],
  mouth: readonly TimedValue[],
  t0: number,
  t1: number,
  binMs = AV_BIN_MS,
): LagEstimate | null {
  if (!coversWindow(audio, t0, t1) || !coversWindow(mouth, t0, t1)) return null;
  const a = binSeries(audio, t0, t1, binMs);
  const v = binSeries(mouth, t0, t1, binMs);
  const speech = a.filter((x) => x > AV_SPEECH_RMS).length;
  if (speech < a.length * 0.2) return null;
  const estimate = xcorrLag(a, v, binMs);
  return estimate && estimate.corr >= AV_MIN_CORR ? estimate : null;
}

// ------------------------------------------------------------------ getStats

export interface InboundCounters {
  audio: Record<string, number>;
  video: Record<string, number>;
}

export interface PlayoutStats {
  /** Average jitter-buffer delay of frames emitted since the previous poll, ms. */
  audioJitterBufferMs: number | null;
  videoJitterBufferMs: number | null;
  /** Video minus audio `estimatedPlayoutTimestamp` (receiver's own sync estimate), ms. */
  playoutDiffMs: number | null;
  videoFps: number | null;
  videoSize: { width: number; height: number } | null;
  framesDecoded: number | null;
  keyFramesDecoded: number | null;
  framesDropped: number | null;
  freezeCount: number | null;
}

const COUNTERS = [
  "jitterBufferDelay",
  "jitterBufferEmittedCount",
  "estimatedPlayoutTimestamp",
  "framesPerSecond",
  "frameWidth",
  "frameHeight",
  "framesDecoded",
  "keyFramesDecoded",
  "framesDropped",
  "freezeCount",
] as const;

function counters(stat: Record<string, unknown>): Record<string, number> {
  const out: Record<string, number> = {};
  for (const key of COUNTERS) {
    const value = stat[key];
    if (typeof value === "number" && Number.isFinite(value)) out[key] = value;
  }
  return out;
}

function recentJitterMs(prev: Record<string, number> | undefined, next: Record<string, number>): number | null {
  const delay = next.jitterBufferDelay;
  const emitted = next.jitterBufferEmittedCount;
  if (delay === undefined || emitted === undefined) return null;
  const dDelay = delay - (prev?.jitterBufferDelay ?? 0);
  const dEmitted = emitted - (prev?.jitterBufferEmittedCount ?? 0);
  return dEmitted > 0 ? (dDelay / dEmitted) * 1000 : null;
}

/** Folds an `RTCStatsReport` (its values) into playout figures; pass the returned counters to the next call. */
export function summarizeInbound(
  prev: InboundCounters | null,
  stats: Iterable<Record<string, unknown>>,
): { counters: InboundCounters; view: PlayoutStats } {
  const next: InboundCounters = { audio: {}, video: {} };
  for (const stat of stats) {
    if (stat.type !== "inbound-rtp" || (stat.kind !== "audio" && stat.kind !== "video")) continue;
    next[stat.kind] = counters(stat);
  }
  const { audio, video } = next;
  const audioPlayout = audio.estimatedPlayoutTimestamp;
  const videoPlayout = video.estimatedPlayoutTimestamp;
  return {
    counters: next,
    view: {
      audioJitterBufferMs: recentJitterMs(prev?.audio, audio),
      videoJitterBufferMs: recentJitterMs(prev?.video, video),
      playoutDiffMs: audioPlayout !== undefined && videoPlayout !== undefined ? videoPlayout - audioPlayout : null,
      videoFps: video.framesPerSecond ?? null,
      videoSize: video.frameWidth && video.frameHeight ? { width: video.frameWidth, height: video.frameHeight } : null,
      framesDecoded: video.framesDecoded ?? null,
      keyFramesDecoded: video.keyFramesDecoded ?? null,
      framesDropped: video.framesDropped ?? null,
      freezeCount: video.freezeCount ?? null,
    },
  };
}

// ------------------------------------------------------------------ browser probe

export interface AvSyncSnapshot {
  /** Median of the recent lag estimates, ms (positive = video later than audio). */
  lagMs: number | null;
  corr: number | null;
  estimates: number;
}

const AUDIO_SAMPLE_MS = 10;
const ESTIMATE_EVERY_MS = 2000;
const KEEP_ESTIMATES = 5;
const SILENCE_FOR_REFERENCE_MS = 800;
const CROP_W = 48;
const CROP_H = 24;

/** Samples the audio track tap and presented video; call `stop()` to release the AudioContext. */
export class AvSyncProbe {
  private readonly audio: TimedValue[] = [];
  private readonly mouth: TimedValue[] = [];
  private readonly lags: LagEstimate[] = [];
  private readonly ctx: AudioContext;
  private readonly analyser: AnalyserNode;
  private readonly source: MediaStreamAudioSourceNode;
  private readonly buffer: Float32Array<ArrayBuffer>;
  private readonly canvas = document.createElement("canvas");
  private readonly draw: CanvasRenderingContext2D | null;
  private reference: Float32Array | null = null;
  private lastSpeechAt = -Infinity;
  private frameHandle: number | null = null;
  private timers: ReturnType<typeof setInterval>[] = [];
  private stopped = false;

  constructor(
    private readonly video: HTMLVideoElement,
    stream: MediaStream,
    private readonly box: MouthBox = DEFAULT_MOUTH_BOX,
  ) {
    this.ctx = new AudioContext();
    void this.ctx.resume().catch((error: unknown) => console.warn("[av-sync] audio probe resume failed", error));
    this.source = this.ctx.createMediaStreamSource(new MediaStream(stream.getAudioTracks()));
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 512;
    this.buffer = new Float32Array(this.analyser.fftSize);
    this.source.connect(this.analyser);
    this.canvas.width = CROP_W;
    this.canvas.height = CROP_H;
    this.draw = this.canvas.getContext("2d", { willReadFrequently: true });
    this.timers.push(setInterval(() => this.sampleAudio(), AUDIO_SAMPLE_MS));
    this.timers.push(setInterval(() => this.estimate(), ESTIMATE_EVERY_MS));
    this.requestFrame();
  }

  snapshot(): AvSyncSnapshot {
    if (!this.lags.length) return { lagMs: null, corr: null, estimates: 0 };
    const sorted = [...this.lags].sort((a, b) => a.lagMs - b.lagMs);
    const mid = sorted[Math.floor(sorted.length / 2)]!;
    return { lagMs: mid.lagMs, corr: mid.corr, estimates: this.lags.length };
  }

  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    for (const timer of this.timers) clearInterval(timer);
    this.timers = [];
    if (this.frameHandle !== null) this.video.cancelVideoFrameCallback(this.frameHandle);
    this.source.disconnect();
    void this.ctx.close().catch((error: unknown) => console.warn("[av-sync] audio probe cleanup failed", error));
  }

  private sampleAudio(): void {
    this.analyser.getFloatTimeDomainData(this.buffer);
    let sum = 0;
    for (const x of this.buffer) sum += x * x;
    const rms = Math.sqrt(sum / this.buffer.length);
    const windowMs = (this.buffer.length / this.ctx.sampleRate) * 1000;
    const now = performance.now();
    if (rms > AV_SPEECH_RMS) this.lastSpeechAt = now;
    this.push(this.audio, { t: now - windowMs / 2, v: rms });
  }

  private requestFrame(): void {
    if (this.stopped) return;
    this.frameHandle = this.video.requestVideoFrameCallback((_now, meta) => {
      this.sampleMouth(meta.expectedDisplayTime);
      this.requestFrame();
    });
  }

  private sampleMouth(displayAt: number): void {
    const { videoWidth: w, videoHeight: h } = this.video;
    if (!this.draw || !w || !h) return;
    if (this.box === DEFAULT_MOUTH_BOX && (w !== 890 || h !== 1920)) return;
    const sx = this.box.x0 * w;
    const sy = this.box.y0 * h;
    this.draw.drawImage(this.video, sx, sy, (this.box.x1 - this.box.x0) * w, (this.box.y1 - this.box.y0) * h, 0, 0, CROP_W, CROP_H);
    const pixels = this.draw.getImageData(0, 0, CROP_W, CROP_H).data;
    const gray = new Float32Array(CROP_W * CROP_H);
    for (let i = 0; i < gray.length; i++) {
      gray[i] = 0.299 * (pixels[i * 4] ?? 0) + 0.587 * (pixels[i * 4 + 1] ?? 0) + 0.114 * (pixels[i * 4 + 2] ?? 0);
    }
    // Openness = distance from a closed-mouth reference learned while the avatar is silent.
    if (performance.now() - this.lastSpeechAt > SILENCE_FOR_REFERENCE_MS) {
      const ref = this.reference;
      if (!ref) this.reference = gray;
      else for (let i = 0; i < gray.length; i++) ref[i] = 0.9 * (ref[i] ?? 0) + 0.1 * (gray[i] ?? 0);
    }
    if (!this.reference) return;
    let diff = 0;
    for (let i = 0; i < gray.length; i++) diff += Math.abs((gray[i] ?? 0) - (this.reference[i] ?? 0));
    this.push(this.mouth, { t: displayAt, v: diff / gray.length });
  }

  private push(series: TimedValue[], value: TimedValue): void {
    series.push(value);
    const cutoff = value.t - AV_WINDOW_MS - AV_MAX_LAG_MS;
    while (series.length && (series[0]?.t ?? 0) < cutoff) series.shift();
  }

  private estimate(): void {
    const t1 = performance.now() - AV_MAX_LAG_MS;
    const estimate = estimateAvLag(this.audio, this.mouth, t1 - AV_WINDOW_MS, t1);
    if (!estimate) {
      this.lags.length = 0;
      return;
    }
    this.lags.push(estimate);
    if (this.lags.length > KEEP_ESTIMATES) this.lags.shift();
  }
}
