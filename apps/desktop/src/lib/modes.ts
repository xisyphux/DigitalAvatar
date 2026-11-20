export type ModeId = "voice" | "gesture" | "vision";

export interface ModeSpec {
  id: ModeId;
  label: string;
  /** Local camera (preview + MediaPipe perception, never uploaded by itself). */
  camera: boolean;
  /** Allow single-frame uploads to the cloud vision model when the orchestrator asks. */
  cameraUpload: boolean;
  description: string;
}

/** Ordered like the iPhone Camera mode strip (left → right). */
export const MODES: readonly ModeSpec[] = [
  { id: "voice", label: "语音", camera: false, cameraUpload: false, description: "仅语音对话，摄像头关闭" },
  { id: "gesture", label: "手势", camera: true, cameraUpload: false, description: "本机识别手势与姿态，画面不出本机" },
  { id: "vision", label: "视觉", camera: true, cameraUpload: true, description: "需要时上传单帧画面给云端视觉模型" },
];

export function isModeId(value: unknown): value is ModeId {
  return MODES.some((m) => m.id === value);
}

export function modeSpec(id: ModeId): ModeSpec {
  return MODES.find((m) => m.id === id)!;
}

export type ModeChange = { kind: "none" } | { kind: "apply"; mode: ModeId } | { kind: "confirm"; mode: ModeId };

/** Switching to a mode that uploads frames requires explicit consent (asked once per app launch). */
export function planModeChange(current: ModeId, target: ModeId, uploadConsented: boolean): ModeChange {
  if (current === target) return { kind: "none" };
  if (modeSpec(target).cameraUpload && !uploadConsented) return { kind: "confirm", mode: target };
  return { kind: "apply", mode: target };
}

/** Neighbouring mode for ←/→ keys; clamps at both ends. */
export function adjacentMode(current: ModeId, delta: -1 | 1): ModeId {
  const index = MODES.findIndex((m) => m.id === current);
  const next = Math.min(MODES.length - 1, Math.max(0, index + delta));
  return MODES[next]!.id;
}
