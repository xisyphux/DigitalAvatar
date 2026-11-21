import type { NormalizedRect } from "./portraitCrop.js";

interface Size {
  width: number;
  height: number;
}

/** Scale the complete photo until one edge fills the stage. */
export function fitAlbumPhoto(stage: Size, photo: Size): Size & { x: number; y: number } {
  const width = Math.min(stage.width, stage.height * photo.width / photo.height);
  const height = Math.min(stage.height, stage.width * photo.height / photo.width);
  return { x: (stage.width - width) / 2, y: (stage.height - height) / 2, width, height };
}

/** Blend the rendered head and neck into the original scene with a soft transition. */
export function portraitSceneMask(face: NormalizedRect): string {
  const radiusX = face.width * 94;
  const radiusY = face.height * 96;
  const centerX = (face.x + face.width / 2) * 100;
  const centerY = (face.y + face.height * 0.57) * 100;
  return `radial-gradient(ellipse ${radiusX.toFixed(3)}% ${radiusY.toFixed(3)}% at ${centerX.toFixed(3)}% ${centerY.toFixed(3)}%, #000 64%, transparent 100%)`;
}
