import { describe, expect, it } from "vitest";
import { binSeries, estimateAvLag, summarizeInbound, xcorrLag, type TimedValue } from "../src/lib/avSync.js";
import { seededRandom } from "./fakes.js";

/** Syllable-like envelope: random bursts of speech with pauses. */
function envelope(bins: number, random: () => number): number[] {
  const out: number[] = [];
  while (out.length < bins) {
    const burst = 5 + Math.floor(random() * 15);
    const level = random() < 0.25 ? 0 : 0.02 + random() * 0.1;
    for (let i = 0; i < burst && out.length < bins; i++) out.push(level);
  }
  return out;
}

describe("binSeries", () => {
  it("averages samples per bin and holds the last value across empty bins", () => {
    const samples: TimedValue[] = [
      { t: 1, v: 2 },
      { t: 5, v: 4 },
      { t: 45, v: 9 },
      { t: 200, v: 100 },
    ];
    expect(binSeries(samples, 0, 100, 20)).toEqual([3, 3, 9, 9, 9]);
  });
});

describe("xcorrLag", () => {
  it("recovers a known video delay and a known video lead", () => {
    const audio = envelope(400, seededRandom(3));
    const delayed = [...new Array<number>(9).fill(0), ...audio].slice(0, audio.length);
    expect(xcorrLag(audio, delayed, 20)).toMatchObject({ lagMs: 180 });
    const early = [...audio.slice(5), ...new Array<number>(5).fill(0)];
    const lead = xcorrLag(audio, early, 20);
    expect(lead?.lagMs).toBe(-100);
    expect(lead?.corr).toBeGreaterThan(0.9);
  });

  it("returns null for flat or too-short series", () => {
    expect(xcorrLag(new Array<number>(400).fill(1), envelope(400, seededRandom(1)))).toBeNull();
    expect(xcorrLag([1, 2, 3], [1, 2, 3])).toBeNull();
  });

  it("normalizes the overlapping samples rather than overstating a truncated peak", () => {
    const audio = envelope(400, seededRandom(3));
    const video = [...new Array<number>(9).fill(0), ...audio].slice(0, audio.length);
    const estimate = xcorrLag(audio, video);
    expect(estimate?.lagMs).toBe(180);
    expect(estimate?.corr).toBeCloseTo(1);
    expect(estimate?.corr).toBeLessThanOrEqual(1);
  });
});

describe("estimateAvLag", () => {
  it("ignores windows without enough speech", () => {
    const silent: TimedValue[] = Array.from({ length: 400 }, (_, i) => ({ t: i * 20, v: 0.001 }));
    const mouth: TimedValue[] = Array.from({ length: 200 }, (_, i) => ({ t: i * 40, v: i % 7 }));
    expect(estimateAvLag(silent, mouth, 0, 8000)).toBeNull();
  });

  it("measures the lag between timestamped audio and 25 fps mouth samples", () => {
    const env = envelope(400, seededRandom(11));
    const audio: TimedValue[] = env.map((v, i) => ({ t: i * 20 + 10, v }));
    const mouth: TimedValue[] = [];
    for (let t = 0; t < 8000; t += 40) mouth.push({ t: t + 120, v: (env[Math.floor(t / 20)] ?? 0) * 50 });
    const estimate = estimateAvLag(audio, mouth, 0, 8000);
    expect(estimate).not.toBeNull();
    expect(Math.abs((estimate?.lagMs ?? 0) - 120)).toBeLessThanOrEqual(20);
  });

  it("does not extrapolate a stopped video across the rest of a speech window", () => {
    const env = envelope(400, seededRandom(11));
    const audio = env.map((v, i) => ({ t: i * 20, v }));
    const stoppedVideo = audio.filter((_, i) => i % 2 === 0 && i < 280);
    expect(estimateAvLag(audio, stoppedVideo, 0, 8000)).toBeNull();
  });
});

describe("summarizeInbound", () => {
  it("derives per-interval jitter-buffer delay and the playout difference", () => {
    const first = summarizeInbound(null, [
      { type: "inbound-rtp", kind: "audio", jitterBufferDelay: 10, jitterBufferEmittedCount: 100 },
      { type: "inbound-rtp", kind: "video", jitterBufferDelay: 5, jitterBufferEmittedCount: 50, keyFramesDecoded: 2 },
      { type: "outbound-rtp", kind: "audio", jitterBufferDelay: 999 },
    ]);
    expect(first.view.audioJitterBufferMs).toBe(100);
    expect(first.view.keyFramesDecoded).toBe(2);
    expect(first.view.playoutDiffMs).toBeNull();
    const second = summarizeInbound(first.counters, [
      { type: "inbound-rtp", kind: "audio", jitterBufferDelay: 16, jitterBufferEmittedCount: 200, estimatedPlayoutTimestamp: 1000 },
      { type: "inbound-rtp", kind: "video", jitterBufferDelay: 5, jitterBufferEmittedCount: 50, estimatedPlayoutTimestamp: 1250 },
    ]);
    expect(second.view.audioJitterBufferMs).toBeCloseTo(60);
    expect(second.view.videoJitterBufferMs).toBeNull();
    expect(second.view.playoutDiffMs).toBe(250);
  });

  it("reports video decoding and preserves zero counts and rates", () => {
    const { view } = summarizeInbound(null, [{
      type: "inbound-rtp", kind: "video", frameWidth: 512, frameHeight: 512,
      framesPerSecond: 0, framesDecoded: 195, freezeCount: 0,
    }]);

    expect(view.videoSize).toEqual({ width: 512, height: 512 });
    expect(view.videoFps).toBe(0);
    expect(view.framesDecoded).toBe(195);
    expect(view.freezeCount).toBe(0);
    expect(summarizeInbound(null, []).view.framesDecoded).toBeNull();
  });
});
