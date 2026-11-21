import type { NormalizedRect } from "./portraitCrop.js";

interface Size {
  width: number;
  height: number;
}

/** Fit the complete photo in the stage without enlarging its source pixels, including on Retina. */
export function fitAlbumPhoto(stage: Size, photo: Size, devicePixelRatio: number): Size & { x: number; y: number } {
  const scale = Math.min(stage.width / photo.width, stage.height / photo.height, 1 / devicePixelRatio);
  const width = photo.width * scale;
  const height = photo.height * scale;
  return { x: (stage.width - width) / 2, y: (stage.height - height) / 2, width, height };
}

/** Feather the edge of the generated face inside its video crop. */
export function portraitFaceMask(face: NormalizedRect): string {
  const radiusX = face.width * 50;
  const radiusY = face.height * 50;
  const centerX = face.x * 100 + radiusX;
  const centerY = face.y * 100 + radiusY;
  return `radial-gradient(ellipse ${radiusX}% ${radiusY}% at ${centerX}% ${centerY}%, #000 70%, transparent 100%)`;
}
