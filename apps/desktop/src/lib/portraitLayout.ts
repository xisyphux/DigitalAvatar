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

/** Feather within each animated patch so stationary parts of the photo retain their original pixels. */
export function paintingSceneMask(regions: readonly NormalizedRect[], photo: Size): string | undefined {
  const scale = Math.min(1, 1024 / Math.max(photo.width, photo.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(photo.width * scale));
  canvas.height = Math.max(1, Math.round(photo.height * scale));
  const context = canvas.getContext("2d");
  if (!context) return undefined;

  context.fillStyle = "#000";
  for (const region of regions) {
    const x = region.x * canvas.width;
    const y = region.y * canvas.height;
    const width = region.width * canvas.width;
    const height = region.height * canvas.height;
    const feather = Math.min(6, width * 0.1, height * 0.1);
    context.save();
    context.beginPath();
    context.rect(x, y, width, height);
    context.clip();
    context.filter = `blur(${feather / 2}px)`;
    context.fillRect(x + feather, y + feather, width - 2 * feather, height - 2 * feather);
    context.restore();
  }
  return `url("${canvas.toDataURL()}")`;
}
