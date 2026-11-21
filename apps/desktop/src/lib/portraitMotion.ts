export type PortraitGesture = "nod" | "tilt" | "shake";

export interface PortraitMotionCue {
  id: number;
  gesture: PortraitGesture;
  createdAtMs: number;
}

const END_WORD = String.raw`(?=[\s，,。.!！?？:：；;、]|$)`;
const NOD = new RegExp(String.raw`^(?:是的|当然可以|没问题|没错|我同意|好的|谢谢你|谢谢|明白了|yes|absolutely|of course|thank you|no problem)${END_WORD}`, "iu");
const SHAKE = new RegExp(String.raw`^(?:不是的|我不同意|不建议这样做|不行|I disagree|I wouldn't recommend)${END_WORD}`, "iu");
const TILT = /^(?:我不太确定|我不确定|你是指|你是想问|你的意思是|could you clarify\b|do you mean\b|I(?:'m| am) not sure\b)/iu;

/** Match only high-confidence openings. Ordinary narration remains still. */
export function portraitGesture(text: string, complete: boolean): PortraitGesture | null {
  const leading = text.trimStart();
  // Streaming chunks can stop in the middle of a word such as "当然可以讨论".
  const input = complete ? leading : leading + "\u0000";
  if (NOD.test(input)) return "nod";
  if (SHAKE.test(input) || /^no(?=[,.!?]|$)/iu.test(input)) return "shake";
  return TILT.test(input) ? "tilt" : null;
}

/** At most one cue per assistant text stream, including multipart replies and canceled streams. */
export class PortraitMotionPlanner {
  private stream: string | null = null;
  private opening = "";
  private issued = false;
  private nextId = 0;
  private retiredStreams: string[] = [];

  update(stream: string, text: string, fullText: boolean, complete: boolean, now: number): PortraitMotionCue | null | undefined {
    if (this.retiredStreams.includes(stream)) return undefined;
    const newStream = this.stream !== stream;
    if (newStream) {
      if (this.stream !== null) this.retiredStreams = [...this.retiredStreams, this.stream].slice(-8);
      this.stream = stream;
      this.opening = "";
      this.issued = false;
    }
    if (this.issued) return undefined;
    this.opening = (fullText ? text : this.opening + text).slice(0, 120);
    const gesture = portraitGesture(this.opening, complete);
    if (!gesture) return newStream ? null : undefined;
    this.issued = true;
    return { id: ++this.nextId, gesture, createdAtMs: now };
  }

  cancel(): void {
    this.issued = true;
  }
}

const DURATIONS: Record<PortraitGesture, number> = { nod: 760, shake: 870, tilt: 1060 };

/** A single small gesture with zero position and slope at both ends. */
export function paintingPose(gesture: PortraitGesture, elapsedMs: number): readonly [number, number, number] | null {
  const phase = elapsedMs / DURATIONS[gesture];
  if (phase >= 1) return null;
  const pulse = Math.sin(Math.PI * Math.max(0, phase)) ** 2;
  if (gesture === "nod") return [0.012 * pulse, 0.42 * pulse, 0.2 * pulse];
  if (gesture === "tilt") return [-0.033 * pulse, -0.08 * pulse, 0.24 * pulse];
  const swing = pulse * Math.sin(2 * Math.PI * phase);
  return [0.048 * swing, 0.08 * pulse, 0.2 * swing];
}
