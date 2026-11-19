import {
  FaceLandmarker,
  type FaceLandmarkerResult,
  FilesetResolver,
  GestureRecognizer,
  type GestureRecognizerResult,
  PoseLandmarker,
  type PoseLandmarkerResult,
} from "@mediapipe/tasks-vision";
import type { Handedness } from "@da/protocol";
import { headPoseFromMatrix } from "./headGesture.js";
import type { HandObservation, PerceptionFrame } from "./types.js";

/** Official Google-hosted model bundles (downloaded by the browser at runtime). */
export const DEFAULT_MODEL_URLS = {
  gestureRecognizer:
    "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task",
  faceLandmarker:
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
  poseLandmarker:
    "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
} as const;

export interface MediaPipePerceptionOptions {
  /** Directory containing `vision_wasm_internal.{js,wasm}` from `@mediapipe/tasks-vision/wasm`. */
  wasmBaseUrl: string;
  models: { gestureRecognizer: string; faceLandmarker: string; poseLandmarker: string };
  /** Analysis rate; keep low (10–15) to leave CPU/GPU for media. */
  fps: number;
  numHands: number;
  numFaces: number;
  numPoses: number;
  delegate: "CPU" | "GPU";
  /** Set when the analysed image is horizontally mirrored; swaps handedness back to the subject's. */
  mirrored: boolean;
}

export const DEFAULT_MEDIAPIPE_OPTIONS: MediaPipePerceptionOptions = {
  wasmBaseUrl: "/mediapipe/wasm",
  models: { ...DEFAULT_MODEL_URLS },
  fps: 12,
  numHands: 2,
  numFaces: 1,
  numPoses: 2,
  delegate: "GPU",
  mirrored: false,
};

function toHandedness(label: string | undefined, mirrored: boolean): Handedness {
  const left = (label ?? "").toLowerCase() === "left";
  return left !== mirrored ? "left" : "right";
}

/** Pure conversion from MediaPipe task results to a detector frame (unit-testable). */
export function toPerceptionFrame(
  timestampMs: number,
  gestures: Pick<GestureRecognizerResult, "landmarks" | "handedness" | "gestures"> | null,
  faces: Pick<FaceLandmarkerResult, "faceLandmarks" | "facialTransformationMatrixes"> | null,
  poses: Pick<PoseLandmarkerResult, "landmarks"> | null,
  mirrored = false,
): PerceptionFrame {
  const hands: HandObservation[] = (gestures?.landmarks ?? []).map((landmarks, i) => {
    const handed = gestures?.handedness[i]?.[0];
    const top = gestures?.gestures[i]?.[0];
    return {
      handedness: toHandedness(handed?.categoryName, mirrored),
      handednessScore: handed?.score ?? 0,
      landmarks,
      gesture: top && top.categoryName !== "None" ? { category: top.categoryName, score: top.score } : null,
    };
  });
  const faceCount = faces?.faceLandmarks.length ?? 0;
  const matrices = faces?.facialTransformationMatrixes ?? [];
  return {
    timestampMs,
    hands,
    faces: Array.from({ length: faceCount }, (_, i) => {
      const m = matrices[i];
      return { headPose: m ? headPoseFromMatrix(m.data) : null };
    }),
    poses: (poses?.landmarks ?? []).map((landmarks) => ({ landmarks })),
  };
}

/**
 * Thin browser wrapper around MediaPipe Tasks Vision. Runs GestureRecognizer, FaceLandmarker
 * (with facial transformation matrices for head pose) and PoseLandmarker on a `<video>` at a
 * low fixed rate. Everything stays on the device; only derived events leave it.
 */
export class MediaPipePerception {
  private timer: ReturnType<typeof setTimeout> | null = null;
  private lastVideoTime = -1;
  private lastTaskTimestamp = 0;

  private constructor(
    private readonly options: MediaPipePerceptionOptions,
    private readonly gesture: GestureRecognizer,
    private readonly face: FaceLandmarker,
    private readonly pose: PoseLandmarker,
  ) {}

  static async create(options: Partial<MediaPipePerceptionOptions> = {}): Promise<MediaPipePerception> {
    const o: MediaPipePerceptionOptions = {
      ...DEFAULT_MEDIAPIPE_OPTIONS,
      ...options,
      models: { ...DEFAULT_MEDIAPIPE_OPTIONS.models, ...options.models },
    };
    const fileset = await FilesetResolver.forVisionTasks(o.wasmBaseUrl);
    const base = (modelAssetPath: string) => ({ modelAssetPath, delegate: o.delegate });
    const [gesture, face, pose] = await Promise.all([
      GestureRecognizer.createFromOptions(fileset, {
        baseOptions: base(o.models.gestureRecognizer),
        runningMode: "VIDEO",
        numHands: o.numHands,
      }),
      FaceLandmarker.createFromOptions(fileset, {
        baseOptions: base(o.models.faceLandmarker),
        runningMode: "VIDEO",
        numFaces: o.numFaces,
        outputFacialTransformationMatrixes: true,
      }),
      PoseLandmarker.createFromOptions(fileset, {
        baseOptions: base(o.models.poseLandmarker),
        runningMode: "VIDEO",
        numPoses: o.numPoses,
      }),
    ]);
    return new MediaPipePerception(o, gesture, face, pose);
  }

  get running(): boolean {
    return this.timer !== null;
  }

  start(video: HTMLVideoElement, onFrame: (frame: PerceptionFrame) => void): void {
    this.stop();
    const interval = 1000 / Math.max(1, this.options.fps);
    const tick = (): void => {
      const started = performance.now();
      const frame = this.analyse(video);
      if (frame !== null) onFrame(frame);
      const spent = performance.now() - started;
      this.timer = setTimeout(tick, Math.max(0, interval - spent));
    };
    this.timer = setTimeout(tick, 0);
  }

  stop(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }

  close(): void {
    this.stop();
    this.gesture.close();
    this.face.close();
    this.pose.close();
  }

  private analyse(video: HTMLVideoElement): PerceptionFrame | null {
    if (video.readyState < 2 || video.videoWidth === 0 || video.currentTime === this.lastVideoTime) {
      return null;
    }
    this.lastVideoTime = video.currentTime;
    // MediaPipe requires strictly increasing task timestamps.
    const taskTs = Math.max(performance.now(), this.lastTaskTimestamp + 1);
    this.lastTaskTimestamp = taskTs;
    const gestures = this.gesture.recognizeForVideo(video, taskTs);
    const faces = this.face.detectForVideo(video, taskTs);
    const poses = this.pose.detectForVideo(video, taskTs);
    const epochMs = Math.round(performance.timeOrigin + taskTs);
    return toPerceptionFrame(epochMs, gestures, faces, poses, this.options.mirrored);
  }
}
