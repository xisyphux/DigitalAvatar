import type { TurnPayload, TurnPhase } from "@da/protocol";

export interface TurnTiming {
  turnId: string;
  phase: TurnPhase;
  usedVision: boolean;
  /** Orchestrator-measured ms from turn start to vision lookup / first LLM token / completion. */
  visionMs: number | null;
  firstTokenMs: number | null;
  totalMs: number | null;
  detail: string | null;
}

export interface LatencyState {
  current: TurnTiming | null;
  recent: TurnTiming[];
}

export const EMPTY_LATENCY: LatencyState = { current: null, recent: [] };

const TERMINAL: ReadonlySet<TurnPhase> = new Set(["completed", "cancelled", "failed"]);

/** Folds `assistant.turn` events into per-turn timings (latest first in `recent`). */
export function latencyReducer(state: LatencyState, turn: TurnPayload, keep = 10): LatencyState {
  const base: TurnTiming =
    state.current?.turnId === turn.turn_id
      ? state.current
      : (state.recent.find((t) => t.turnId === turn.turn_id) ?? {
          turnId: turn.turn_id,
          phase: turn.phase,
          usedVision: false,
          visionMs: null,
          firstTokenMs: null,
          totalMs: null,
          detail: null,
        });
  const next: TurnTiming = {
    ...base,
    phase: turn.phase,
    usedVision: base.usedVision || turn.used_vision === true,
    visionMs: turn.phase === "vision_lookup" ? turn.elapsed_ms : base.visionMs,
    firstTokenMs: turn.phase === "first_token" ? turn.elapsed_ms : base.firstTokenMs,
    totalMs: TERMINAL.has(turn.phase) ? turn.elapsed_ms : base.totalMs,
    detail: turn.detail ?? base.detail,
  };
  if (!TERMINAL.has(turn.phase)) return { ...state, current: next };
  const recent = [next, ...state.recent.filter((t) => t.turnId !== turn.turn_id)].slice(0, keep);
  return { current: state.current?.turnId === turn.turn_id ? null : state.current, recent };
}

export function median(values: number[]): number | null {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid]! : (sorted[mid - 1]! + sorted[mid]!) / 2;
}
