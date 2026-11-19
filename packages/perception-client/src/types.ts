import type { Handedness } from "@da/protocol";

/** Normalized image landmark (x/y in [0,1], origin top-left, y grows downwards). */
export interface Landmark {
  x: number;
  y: number;
  z?: number;
  visibility?: number;
}

export interface HandObservation {
  /** Subject's hand (MediaPipe convention for a non-mirrored input image). */
  handedness: Handedness;
  handednessScore: number;
  /** 21 hand landmarks (0 = wrist). */
  landmarks: Landmark[];
  /** Top MediaPipe gesture category, e.g. `Thumb_Up`; `None` when nothing was recognized. */
  gesture: { category: string; score: number } | null;
}

export interface HeadPose {
  /** Positive = looking up/down depending on camera convention; only relative changes matter. */
  pitchDeg: number;
  yawDeg: number;
  rollDeg: number;
}

export interface FaceObservation {
  headPose: HeadPose | null;
}

export interface PoseObservation {
  /** 33 BlazePose landmarks (0 = nose, 11/12 = shoulders, 15/16 = wrists). */
  landmarks: Landmark[];
}

/** One analysed video frame. `timestampMs` is Unix epoch milliseconds. */
export interface PerceptionFrame {
  timestampMs: number;
  hands: HandObservation[];
  faces: FaceObservation[];
  poses: PoseObservation[];
}
