import { containsTriggerToken, type TriggerPayload } from "@da/protocol";

const GESTURE_LABELS: Record<string, string> = {
  wave_hand: "挥手",
  thumbs_up: "点赞",
  thumbs_down: "踩",
  open_palm: "张开手掌",
  victory: "比耶",
  pointing_up: "食指向上",
  closed_fist: "握拳",
  i_love_you: "我爱你手势",
  nod: "点头",
  head_shake: "摇头",
};

const POSE_LABELS: Record<string, string> = {
  hand_raised: "举手",
  leaning_in: "身体前倾",
};

/** Human-readable note for a trigger reason such as `gesture:wave_hand` or `presentation:slide:3`. */
export function triggerNote(reason: string): string {
  if (reason === "presentation:closing") return "讲解收尾";
  const slide = /^presentation:slide:(\d+)$/.exec(reason);
  if (slide) return `讲解第 ${slide[1]} 页`;
  const [kind, value = ""] = reason.split(":", 2);
  const label = kind === "gesture" ? GESTURE_LABELS[value] : kind === "pose" ? POSE_LABELS[value] : undefined;
  return label ? `检测到${label}` : `检测到动作（${reason}）`;
}

/** Whether a trigger is past `expires_at_ms` (server clock). `clockOffsetMs`: server ≈ local + offset. */
export function isTriggerExpired(trigger: TriggerPayload, localNowMs: number, clockOffsetMs = 0): boolean {
  return localNowMs + clockOffsetMs >= trigger.expires_at_ms;
}

/**
 * Tracks triggers sent to the avatar so their echoes can be hidden from the transcript.
 * A trigger token is only ever sent once.
 */
export class TriggerTracker {
  private readonly sent = new Map<string, number>();

  constructor(private readonly maxEntries = 64) {}

  /** Returns true if the trigger should be forwarded now (fresh, not seen before). */
  accept(trigger: TriggerPayload, localNowMs: number, clockOffsetMs = 0): boolean {
    if (this.sent.has(trigger.token) || isTriggerExpired(trigger, localNowMs, clockOffsetMs)) return false;
    this.sent.set(trigger.token, localNowMs);
    while (this.sent.size > this.maxEntries) {
      const oldest = this.sent.keys().next().value;
      if (oldest === undefined) break;
      this.sent.delete(oldest);
    }
    return true;
  }

  /** Echoed human text that consists of / contains a trigger token must not be shown verbatim. */
  isTriggerEcho(text: string): boolean {
    return containsTriggerToken(text);
  }
}
