"""Audio-driven painting animation that samples the uploaded image directly."""

from __future__ import annotations

import math
from itertools import pairwise

import cv2
import numpy as np
from loguru import logger
from PIL import Image, ImageOps
from scipy.signal import butter, sosfilt

from da_bridge.flashhead_portrait_framing import (
    FaceRegion,
    OverlayRectangle,
    PortraitScene,
    scene_geometry,
    verify_scene_face,
)

_MAX_FRAME_SIDE = 768
_FACE_OVAL = (10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379,
              378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162,
              21, 54, 103, 67, 109)
MOUTH_TOP = (78, 191, 80, 81, 82, 13, 312, 311, 310, 415, 308)
MOUTH_BOTTOM = (78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308)
EYE_CONTOURS = (
    ((33, 246, 161, 160, 159, 158, 157, 173, 133), (33, 7, 163, 144, 145, 153, 154, 155, 133)),
    ((362, 398, 384, 385, 386, 387, 388, 466, 263), (362, 382, 381, 380, 374, 373, 390, 249, 263)),
)


def _smoothstep(values: np.ndarray | float) -> np.ndarray:
    values = np.clip(values, 0, 1)
    return values * values * (3 - 2 * values)


class _LocalPatch:
    def __init__(self, image: np.ndarray, center: np.ndarray, tangent: np.ndarray,
                 along_radius: float, across_radius: float) -> None:
        self.image = image
        self.center = center.astype(np.float32)
        self.tangent = tangent.astype(np.float32)
        self.normal = np.array([-self.tangent[1], self.tangent[0]], dtype=np.float32)
        radius = np.abs(self.tangent) * along_radius + np.abs(self.normal) * across_radius
        minimum = np.maximum(np.floor(center - radius).astype(int), 0)
        maximum = np.minimum(np.ceil(center + radius + 1).astype(int), [image.shape[1], image.shape[0]])
        self.left, self.top = minimum
        self.right, self.bottom = maximum
        grid_x, grid_y = np.meshgrid(np.arange(self.left, self.right, dtype=np.float32),
                                     np.arange(self.top, self.bottom, dtype=np.float32))
        self.x = (grid_x - center[0]) * tangent[0] + (grid_y - center[1]) * tangent[1]
        self.y = (grid_x - center[0]) * self.normal[0] + (grid_y - center[1]) * self.normal[1]
        self._mask: np.ndarray | None = None

    def clip_to_face(self, oval: np.ndarray) -> None:
        mask = np.zeros(self.x.shape, dtype=np.uint8)
        polygon = np.rint(oval - np.array((self.left, self.top))).astype(np.int32)
        cv2.fillPoly(mask, [polygon], 1)
        # Leave a small stationary boundary inside the outline before the visibly moving pixels.
        self._mask = cv2.erode(mask, np.ones((3, 3), np.uint8)).astype(bool)

    def motion_region(self, width: int, height: int) -> OverlayRectangle | None:
        if self._mask is None or self.left >= width or self.top >= height:
            return None
        # Discard encoder padding before normalizing to the image displayed by the desktop.
        mask = self._mask[:height - self.top, :width - self.left]
        rows = np.flatnonzero(mask.any(axis=1))
        cols = np.flatnonzero(mask.any(axis=0))
        if not rows.size or not cols.size:
            return None
        return {
            "x": (self.left + int(cols[0])) / width,
            "y": (self.top + int(rows[0])) / height,
            "width": int(cols[-1] - cols[0] + 1) / width,
            "height": int(rows[-1] - rows[0] + 1) / height,
        }

    def project(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        relative = points - self.center
        return relative @ self.tangent, relative @ self.normal

    def sample(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        map_x = x * self.tangent[0] + y * self.normal[0] + self.center[0]
        map_y = x * self.tangent[1] + y * self.normal[1] + self.center[1]
        return cv2.remap(self.image, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)

    def write(self, image: np.ndarray, pixels: np.ndarray) -> None:
        target = image[self.top:self.bottom, self.left:self.right]
        if self._mask is not None:
            np.copyto(target, pixels, where=self._mask[:, :, None])


class _MouthPatch(_LocalPatch):
    def __init__(self, image: np.ndarray, face: np.ndarray) -> None:
        left, right = face[[61, 291]]
        width = float(np.linalg.norm(right - left))
        if width < 12:
            raise ValueError("the reference mouth is too small for discrete pixel motion")
        center = (face[13] + face[14]) / 2
        super().__init__(image, center, (right - left) / width, width * .94, width * .66)
        self.width = width
        self.seam_x, self.seam_y = self.project((face[list(MOUTH_TOP)] + face[list(MOUTH_BOTTOM)]) / 2)
        seam_depth = np.linspace(self.seam_x[1], self.seam_x[-2], 35, dtype=np.float32)[None, :]
        seam = self.sample(seam_depth, np.interp(seam_depth, self.seam_x, self.seam_y))
        self.dark_reference = np.percentile(seam[0], 30, axis=0).astype(np.float32)
        self.seam_at_destination = np.interp(self.x, self.seam_x, self.seam_y).astype(np.float32)

    def draw(self, image: np.ndarray, opening: float, rounded: float, spread: float) -> None:
        if max(opening, rounded, spread) < .004:
            return
        width = self.width
        dest_y = self.y - self.seam_at_destination
        outer_x = _smoothstep((width * .87 - np.abs(self.x)) / (width * .44))
        outer_y = _smoothstep((width * .57 - np.abs(dest_y)) / (width * .44))
        # Round vowels gather corners inward while front vowels spread the lip profile.
        source_x = self.x * (1 + (.255 * rounded - .14 * spread) * outer_x * outer_y)
        seam = np.interp(source_x, self.seam_x, self.seam_y).astype(np.float32)
        lip_center = (self.seam_x[0] + self.seam_x[-1]) / 2
        half_span = (self.seam_x[-1] - self.seam_x[0]) / 2
        normalized_x = (source_x - lip_center) / max(1, half_span)
        profile = np.clip(1 - normalized_x ** 2, 0, 1) ** 1.24
        top_open = width * opening * (.064 + .036 * rounded) * profile
        down_open = width * opening * (.176 + .020 * rounded - .042 * spread) * profile
        up_fade = _smoothstep((width * .37 + dest_y) / (width * .22))
        down_fade = _smoothstep((width * .54 - dest_y) / (width * .30))
        shift_y = np.where(dest_y < 0, top_open * up_fade, -down_open * down_fade)
        seam_change = (seam - self.seam_at_destination) * outer_y
        pixels = self.sample(source_x, self.y + shift_y + seam_change)
        if opening > .07:
            # Reuse pigments from the original mouth seam to shade newly exposed oral space.
            inner_depth = (.55 + .30 * np.clip((dest_y + top_open) / np.maximum(top_open + down_open, .1), 0, 1))
            alpha = _smoothstep((np.minimum(dest_y + top_open, down_open - dest_y) - .05) / .81).astype(np.float32)
            if float(alpha.max()) > 0:
                seam_texture = self.sample(source_x, seam).astype(np.float32)
                cavity = (.50 * seam_texture + .50 * self.dark_reference) * inner_depth[:, :, None]
                pixels = np.clip(pixels * (1 - alpha[:, :, None]) + cavity * alpha[:, :, None], 0, 255).astype(np.uint8)
        self.write(image, pixels)


class _EyePatch(_LocalPatch):
    def __init__(self, image: np.ndarray, face: np.ndarray, upper: tuple[int, ...], lower: tuple[int, ...]) -> None:
        left, right = face[[upper[0], upper[-1]]]
        width = float(np.linalg.norm(right - left))
        if width < 3:
            raise ValueError("reference eyelid is too small")
        super().__init__(image, (right + left) / 2, (right - left) / width, width * .70, width * .55)
        self.width = width
        ux, uy = self.project(face[list(upper)])
        lx, ly = self.project(face[list(lower)])
        uorder, lorder = ux.argsort(), lx.argsort()
        self.upper = np.interp(self.x, ux[uorder], uy[uorder]).astype(np.float32)
        self.lower = np.interp(self.x, lx[lorder], ly[lorder]).astype(np.float32)
        self.opening = np.maximum(0, self.lower - self.upper)
        self.side = _smoothstep((width * .53 - np.abs(self.x)) / (width * .16))

    def draw(self, image: np.ndarray, blink: float) -> None:
        if blink < .004:
            return
        displacement = self.opening * self.side * blink
        upper_dest = self.upper + .83 * displacement
        lower_dest = self.lower - .17 * displacement
        upper_guard = self.upper - .37 * self.width
        lower_guard = self.lower + .30 * self.width
        along_upper = np.clip((self.y - upper_guard) / np.maximum(upper_dest - upper_guard, .1), 0, 1)
        along_lower = np.clip((lower_guard - self.y) / np.maximum(lower_guard - lower_dest, .1), 0, 1)
        between = (self.y - upper_dest) * self.opening / np.maximum(lower_dest - upper_dest, .06) + self.upper
        src_y = np.where(self.y < upper_dest, self.y - .83 * displacement * along_upper,
                         np.where(self.y > lower_dest, self.y + .17 * displacement * along_lower, between))
        self.write(image, self.sample(self.x, src_y))


def _blink_at(seconds: float, side: int) -> float:
    elapsed = seconds - side * .010
    if elapsed < 10:
        nearest = min((1.74, 4.64, 8.51), key=lambda point: abs(elapsed - point))
    else:
        nearest = 12.33 + max(0, round((elapsed - 12.33) / 3.74)) * 3.74
    delta = elapsed - nearest
    half = .075 if delta < 0 else .128
    if abs(delta) >= half:
        return 0.0
    return .92 * (1 + math.cos(math.pi * delta / half)) / 2


class PaintingPortrait:
    """Read-only reference pixels and precomputed local texture coordinates."""

    def __init__(self, pixels: np.ndarray, landmarks: np.ndarray | None = None) -> None:
        self.pixels = pixels
        self.pixels.setflags(write=False)
        self.mouth: _MouthPatch | None = None
        self.eyes: tuple[_EyePatch, ...] = ()
        if landmarks is not None:
            self.mouth = _MouthPatch(pixels, landmarks)
            self.eyes = tuple(_EyePatch(pixels, landmarks, *contour) for contour in EYE_CONTOURS)
            for patch in (self.mouth, *self.eyes):
                patch.clip_to_face(landmarks[list(_FACE_OVAL)])

    def motion_regions(self, width: int, height: int) -> list[OverlayRectangle]:
        if self.mouth is None:
            return []
        return [
            region for patch in (self.mouth, *self.eyes)
            if (region := patch.motion_region(width, height)) is not None
        ]

    def render(self, motion: np.ndarray, seconds: float) -> np.ndarray:
        if self.mouth is None:
            return self.pixels
        blinks = tuple(_blink_at(seconds, side) for side in range(len(self.eyes)))
        if max(float(motion.max()), *blinks) < .004:
            return self.pixels
        frame = self.pixels.copy()
        self.mouth.draw(frame, *motion)
        for eye, blink in zip(self.eyes, blinks, strict=True):
            eye.draw(frame, blink)
        return frame


def prepare_painting_portrait(
    image: Image.Image, region: FaceRegion | None, *, layered: bool = False,
) -> tuple[PaintingPortrait, PortraitScene | None]:
    output_side = min(max(image.size), _MAX_FRAME_SIDE)
    face = verify_scene_face(image, region, output_side=output_side, renderer="Painting")
    if face is not None and np.isfinite(face.landmarks).all():
        resized = image if max(image.size) == output_side else ImageOps.contain(
            image, (output_side, output_side), Image.Resampling.LANCZOS)
        width, height = resized.size
        landmarks = face.landmarks * (np.array(resized.size) / np.array(image.size))
        # BGR for the OAC video callback. Pad only the right or bottom edge for 4:2:0.
        bgr = np.ascontiguousarray(np.asarray(resized)[:, :, ::-1])
        pixels = np.pad(bgr, ((0, height % 2), (0, width % 2), (0, 0)), mode="edge")
        try:
            portrait = PaintingPortrait(pixels, landmarks)
        except ValueError:
            logger.info("Painting portrait scene status=features_too_small input={}x{}", *image.size)
        else:
            regions = portrait.motion_regions(width, height)
            if regions:
                source = {"x": 0.0, "y": 0.0, "width": width / pixels.shape[1], "height": height / pixels.shape[0]}
                geometry = scene_geometry(image.size, face.box, source)
                geometry["regions"] = regions
                if layered:
                    from da_bridge.painting_layers import encode_layer_atlas, prepare_painting_layers

                    layers = prepare_painting_layers(bgr, landmarks)
                    atlas = encode_layer_atlas(layers) if layers is not None else None
                    if atlas is not None and layers is not None:
                        geometry["layers"] = {
                            "atlas": atlas, "width": width, "height": height,
                            "pivot_x": layers.pivot[0] / width, "pivot_y": layers.pivot[1] / height,
                            "shoulder_y": (layers.shoulders[0][1] + layers.shoulders[1][1]) / (2 * height),
                        }
                logger.info("Painting portrait scene status=ready input={}x{} content={}x{} regions={}",
                            *image.size, width, height, len(regions))
                return portrait, geometry
            logger.info("Painting portrait scene status=no_motion_region input={}x{}", *image.size)
    # WebRTC keeps paired video and audio clocks when the client has no usable face mapping.
    return PaintingPortrait(np.zeros((64, 64, 3), dtype=np.uint8)), None


class WaveformMouth:
    """Causal spectral envelope that tracks speech, lip opening, rounding and spreading."""

    def __init__(self, sample_rate: int) -> None:
        self._window = np.hanning(round(sample_rate * .040))
        self._energy = np.sum(self._window ** 2)
        frequencies = np.fft.rfftfreq(1024, 1 / sample_rate)
        edges = np.searchsorted(frequencies, (110, 550, 1250, 2600, 6500))
        self._bands = tuple(slice(start, end) for start, end in pairwise(edges))
        self._filter = butter(2, 80, "highpass", fs=sample_rate, output="sos")
        self.reset()

    def reset(self) -> None:
        self._history = np.zeros(len(self._window))
        self._filter_state = np.zeros((len(self._filter), 2))
        self._reference = .062
        self._mouth = np.zeros(3)

    def update(self, audio: np.ndarray) -> np.ndarray:
        if audio.size:
            speech, self._filter_state = sosfilt(self._filter, np.nan_to_num(audio), zi=self._filter_state)
            self._history = np.concatenate((self._history, speech))[-len(self._window):]
        samples = self._history * self._window
        rms = math.sqrt(float(samples @ samples / self._energy))
        self._reference = max(.045, min(.30, max(rms, .989 * self._reference)))
        amplitude = float(_smoothstep((math.log(max(.0001, rms) / self._reference) + 3.05) / 3.12))
        power = np.abs(np.fft.rfft(samples, 1024)) ** 2
        low, mouth, middle, high = (float(np.sum(power[band])) for band in self._bands)
        total = low + mouth + middle + high + 1e-10
        strength = (mouth + .45 * middle) / total
        plain = amplitude * (.28 + 1.25 * math.sqrt(strength)) * (1 - .33 * high / total)
        spread = float(np.clip((middle / total - .14) * 2.8, 0, 1))
        rounded = float(np.clip((low / total - .46) * 2.1, 0, .8)) * (1 - spread)
        closure = _smoothstep((low / total - .82) / .15) * _smoothstep((.33 - amplitude) / .24)
        target = np.array((min(plain, 1) * (1 - .75 * closure), amplitude * rounded, amplitude * spread))
        self._mouth += np.where(target > self._mouth, (.82, .57, .61), (.90, .72, .76)) * (target - self._mouth)
        if amplitude < .012 and self._mouth[0] < .015:
            self._mouth.fill(0)
        return self._mouth.copy()


