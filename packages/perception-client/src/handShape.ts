import type { Landmark } from "./types.js";

const WRIST = 0;
// [pip, tip] for index, middle, ring, pinky.
const FINGERS: ReadonlyArray<readonly [number, number]> = [
  [6, 8],
  [10, 12],
  [14, 16],
  [18, 20],
];

function dist(a: Landmark, b: Landmark): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

/** Number of extended non-thumb fingers (tip clearly farther from the wrist than the PIP joint). */
export function extendedFingerCount(landmarks: readonly Landmark[], ratio = 1.1): number {
  const wrist = landmarks[WRIST];
  if (wrist === undefined || landmarks.length < 21) return 0;
  let count = 0;
  for (const [pip, tip] of FINGERS) {
    const p = landmarks[pip];
    const t = landmarks[tip];
    if (p !== undefined && t !== undefined && dist(wrist, t) > dist(wrist, p) * ratio) count++;
  }
  return count;
}

/** Landmark heuristic used when the gesture classifier is unsure (e.g. motion blur while waving). */
export function looksLikeOpenPalm(landmarks: readonly Landmark[]): boolean {
  return extendedFingerCount(landmarks) >= 4;
}
