import { useEffect, useState } from "react";
import { AvSyncProbe, summarizeInbound, type AvSyncSnapshot, type InboundCounters, type PlayoutStats } from "../lib/avSync.js";

export interface AvDiagnostics {
  sync: AvSyncSnapshot;
  playout: PlayoutStats | null;
}

const POLL_MS = 1000;
const EMPTY: AvDiagnostics = { sync: { lagMs: null, corr: null, estimates: 0 }, playout: null };

/** Runs the A/V sync probe and getStats polling while `enabled` (HUD visible). */
export function useAvSync(
  enabled: boolean,
  video: HTMLVideoElement | null,
  stream: MediaStream | null,
  stats: () => Promise<RTCStatsReport | null>,
): AvDiagnostics {
  const [diagnostics, setDiagnostics] = useState<AvDiagnostics>(EMPTY);
  useEffect(() => {
    if (!enabled || !video || !stream || !stream.getAudioTracks().length || !("requestVideoFrameCallback" in video)) {
      setDiagnostics(EMPTY);
      return;
    }
    let probe: AvSyncProbe | null = null;
    try {
      probe = new AvSyncProbe(video, stream);
    } catch (error) {
      console.warn("[av-sync] probe unavailable", error);
      probe = null;
    }
    let counters: InboundCounters | null = null;
    let cancelled = false;
    const timer = setInterval(() => {
      void stats()
        .then((report) => {
          if (cancelled) return;
          let playout: PlayoutStats | null = null;
          if (report) {
            const summary = summarizeInbound(counters, report.values() as Iterable<Record<string, unknown>>);
            counters = summary.counters;
            playout = summary.view;
          }
          setDiagnostics({ sync: probe?.snapshot() ?? EMPTY.sync, playout });
        })
        .catch((error: unknown) => console.warn("[av-sync] getStats failed", error));
    }, POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
      probe?.stop();
    };
  }, [enabled, video, stream, stats]);
  return diagnostics;
}
