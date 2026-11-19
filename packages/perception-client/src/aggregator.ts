import type { PerceptionEmission } from "@da/protocol";
import { HandRaisedDetector, type HandRaisedOptions } from "./handRaised.js";
import { HeadGestureDetector, type HeadGestureOptions } from "./headGesture.js";
import { PresenceDetector, type PresenceOptions } from "./presence.js";
import { StaticGestureDebouncer, type StaticGestureOptions } from "./staticGesture.js";
import type { PerceptionFrame } from "./types.js";
import { WaveDetector, type WaveOptions } from "./wave.js";

export interface AggregatorOptions {
  wave: Partial<WaveOptions>;
  head: Partial<HeadGestureOptions>;
  staticGesture: Partial<StaticGestureOptions>;
  handRaised: Partial<HandRaisedOptions>;
  presence: Partial<PresenceOptions>;
}

/**
 * Runs all detectors on each analysed frame and returns protocol-shaped payloads
 * (`perception.gesture` / `perception.pose` / `perception.presence`), ready to be wrapped in an
 * envelope by the control channel.
 */
export class PerceptionAggregator {
  private readonly wave: WaveDetector;
  private readonly head: HeadGestureDetector;
  private readonly staticGesture: StaticGestureDebouncer;
  private readonly handRaised: HandRaisedDetector;
  private readonly presence: PresenceDetector;
  private lastTimestamp = Number.NEGATIVE_INFINITY;

  constructor(options: Partial<AggregatorOptions> = {}) {
    this.wave = new WaveDetector(options.wave);
    this.head = new HeadGestureDetector(options.head);
    this.staticGesture = new StaticGestureDebouncer(options.staticGesture);
    this.handRaised = new HandRaisedDetector(options.handRaised);
    this.presence = new PresenceDetector(options.presence);
  }

  process(frame: PerceptionFrame): PerceptionEmission[] {
    const t = frame.timestampMs;
    if (t <= this.lastTimestamp) return []; // out-of-order or duplicate frame
    this.lastTimestamp = t;
    const out: PerceptionEmission[] = [];

    const people = Math.max(frame.poses.length, frame.faces.length);
    const presence = this.presence.update(t, people);
    if (presence !== null) out.push({ type: "perception.presence", payload: presence });

    const wave = this.wave.update(t, frame.hands);
    if (wave !== null) out.push({ type: "perception.gesture", payload: wave });
    for (const payload of this.staticGesture.update(t, frame.hands)) {
      out.push({ type: "perception.gesture", payload });
    }

    const head = this.head.update(t, frame.faces[0]?.headPose ?? null);
    if (head !== null) out.push({ type: "perception.gesture", payload: head });

    const pose = this.handRaised.update(t, frame.poses);
    if (pose !== null) out.push({ type: "perception.pose", payload: pose });
    return out;
  }

  reset(): void {
    this.wave.reset();
    this.head.reset();
    this.staticGesture.reset();
    this.handRaised.reset();
    this.presence.reset();
    this.lastTimestamp = Number.NEGATIVE_INFINITY;
  }
}
