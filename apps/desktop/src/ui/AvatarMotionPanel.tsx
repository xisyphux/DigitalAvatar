import type { AvatarMotionStatePayload } from "@da/protocol";
import { useEffect, useState } from "react";
import type { AvatarMotionOption } from "../lib/webrtc.js";

/** How long a button stays highlighted after its motion was accepted (cues hold about 3-4 s). */
const ACTIVE_MS = 4000;

interface Props {
  motions: AvatarMotionOption[];
  state: AvatarMotionStatePayload | null;
  disabled: boolean;
  onMotion(motion: string): void;
}

/** Preset motions of a whole-photo Realita call. A motion starts with the next rendered chunk (~1-2 s). */
export function AvatarMotionPanel({ motions, state, disabled, onMotion }: Props) {
  const [active, setActive] = useState<string | null>(null);
  useEffect(() => {
    if (!state?.accepted) return;
    setActive(state.motion);
    const timer = window.setTimeout(() => setActive(null), ACTIVE_MS);
    return () => window.clearTimeout(timer);
  }, [state]);
  if (motions.length === 0) return null;
  return (
    <div className="avatar-motion-panel" role="group" aria-label="数字人动作">
      {motions.map((motion) => (
        <button
          key={motion.id}
          type="button"
          className="album-button"
          data-active={active === motion.id}
          disabled={disabled}
          title={`让数字人${motion.label}（也可以直接说出来）`}
          onClick={() => onMotion(motion.id)}
        >
          {motion.label}
        </button>
      ))}
    </div>
  );
}
