/** The size is relative to the short side. x and y span the square's available travel. */
export interface PortraitCrop {
  readonly x: number;
  readonly y: number;
  readonly size: number;
}

export interface NormalizedRect {
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
}

export interface PortraitOverlay {
  /** The video patch's rectangle in the image. */
  readonly crop: NormalizedRect;
  /** The face's rectangle within the video patch. */
  readonly face: NormalizedRect;
  /** The unpadded photo's rectangle in the square scene video. Omitted on older servers. */
  readonly source?: NormalizedRect;
  /** Animated patches in unpadded photo coordinates, for the painting renderer. */
  readonly regions?: readonly NormalizedRect[];
  readonly layers?: PaintingLayers;
}

export interface WholePortraitOverlay {
  readonly crop: NormalizedRect;
  /** The original composition's location inside the model video frame. */
  readonly source: NormalizedRect;
}

export interface PaintingLayers {
  readonly atlas: string;
  readonly width: number;
  readonly height: number;
  readonly pivotX: number;
  readonly pivotY: number;
  readonly shoulderY: number;
}

export type PortraitRenderer = "whole_scene" | "painting" | "painting_layers";

export const MIN_PORTRAIT_CROP_SIZE = 0.05;
export const DEFAULT_PORTRAIT_CROP: PortraitCrop = { x: 0.5, y: 0.5, size: 1 };

export function validPortraitCrop(crop: PortraitCrop): boolean {
  return Number.isFinite(crop.x) && crop.x >= 0 && crop.x <= 1
    && Number.isFinite(crop.y) && crop.y >= 0 && crop.y <= 1
    && Number.isFinite(crop.size) && crop.size >= MIN_PORTRAIT_CROP_SIZE && crop.size <= 1;
}

/** Resolve a saved crop against the orientation-corrected image used for preview and upload. */
export function portraitRegion(width: number, height: number, crop?: PortraitCrop) {
  if (crop === undefined) return { x: 0, y: 0, width, height };
  if (!validPortraitCrop(crop)) throw new Error("通话取景已失效，请重新设置");
  const side = Math.max(1, Math.round(Math.min(width, height) * crop.size));
  return { x: Math.round((width - side) * crop.x), y: Math.round((height - side) * crop.y), width: side, height: side };
}

function parseNormalizedRect(value: unknown): NormalizedRect | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { x, y, width, height } = value as Record<string, unknown>;
  if (typeof x !== "number" || typeof y !== "number" || typeof width !== "number" || typeof height !== "number"
      || ![x, y, width, height].every(Number.isFinite)) return undefined;
  if (x < 0 || y < 0 || x >= 1 || y >= 1 || width <= 0 || height <= 0 || x + width > 1 || y + height > 1) return undefined;
  return { x, y, width, height };
}

function parsePaintingLayers(value: unknown): PaintingLayers | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { atlas, width, height, pivot_x, pivot_y, shoulder_y } = value as Record<string, unknown>;
  const dimension = (n: unknown): n is number => typeof n === "number" && Number.isInteger(n) && n >= 32 && n <= 768;
  const normalized = (n: unknown): n is number => typeof n === "number" && n > 0 && n < 1;
  if (typeof atlas !== "string" || atlas.length < 44 || atlas.length > 512 * 1024
    || !/^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(atlas)
    || !dimension(width) || !dimension(height)
    || !normalized(pivot_x) || !normalized(pivot_y) || !normalized(shoulder_y)) return undefined;
  return { atlas, width, height, pivotX: pivot_x, pivotY: pivot_y, shoulderY: shoulder_y };
}

export function parsePortraitOverlay(value: unknown): PortraitOverlay | null | undefined {
  if (value === null) return null;
  if (!value || typeof value !== "object") return undefined;
  const record = value as Record<string, unknown>;
  const crop = parseNormalizedRect(record.crop);
  const face = parseNormalizedRect(record.face);
  if (!crop || !face) return undefined;
  if (record.source === undefined) return record.regions === undefined && record.layers === undefined ? { crop, face } : undefined;
  const source = parseNormalizedRect(record.source);
  if (!source) return undefined;
  if (record.regions === undefined) return record.layers === undefined ? { crop, face, source } : undefined;
  if (!Array.isArray(record.regions) || record.regions.length < 1 || record.regions.length > 3) return undefined;
  const regions: NormalizedRect[] = [];
  for (const value of record.regions) {
    const region = parseNormalizedRect(value);
    if (!region) return undefined;
    regions.push(region);
  }
  if (record.layers === undefined) return { crop, face, source, regions };
  const layers = parsePaintingLayers(record.layers);
  return layers ? { crop, face, source, regions, layers } : undefined;
}

export function parseWholePortraitOverlay(value: unknown): WholePortraitOverlay | undefined {
  if (!value || typeof value !== "object") return undefined;
  const record = value as Record<string, unknown>;
  if (Object.keys(record).length !== 2) return undefined;
  const crop = parseNormalizedRect(record.crop);
  const source = parseNormalizedRect(record.source);
  if (!crop || !source || (source.width !== 1 && source.height !== 1)) return undefined;
  const overlay = { crop, source };
  return isPortraitScene(overlay) ? overlay : undefined;
}

/** Only full-photo geometry can be placed over the original. */
export function isPortraitScene(overlay: PortraitOverlay | WholePortraitOverlay): boolean {
  const { crop, source } = overlay;
  return source !== undefined && crop.x === 0 && crop.y === 0 && crop.width === 1 && crop.height === 1;
}
