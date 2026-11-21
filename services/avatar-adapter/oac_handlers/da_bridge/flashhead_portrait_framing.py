"""Automatic head-and-shoulders framing for uploaded FlashHead portraits."""

from __future__ import annotations

import math
from itertools import product
from typing import TypedDict

import numpy as np
from loguru import logger
from PIL import Image

FaceBox = tuple[float, float, float, float]  # left, top, right, bottom in source pixels
CropBox = tuple[int, int, int, int]
_MIN_FACE_PIXELS = 24
_MIN_CENTERED_FACE_FRACTION = 0.32
_CROP_TO_FACE_RATIO = 2.6
_FACE_CENTER_Y = 0.43
_FULL_IMAGE_CONFIDENCE = 0.55
_WINDOW_CONFIDENCE = 0.65
_WINDOW_FRACTION = 0.60
_DUPLICATE_IOU = 0.4


class OverlayRectangle(TypedDict):
    x: float
    y: float
    width: float
    height: float


class PortraitOverlay(TypedDict):
    crop: OverlayRectangle
    face: OverlayRectangle


def _center_square(width: int, height: int) -> CropBox:
    side = min(width, height)
    left, top = (width - side) // 2, (height - side) // 2
    return left, top, left + side, top + side


def _search_windows(width: int, height: int) -> list[CropBox]:
    windows = []
    if width != height:
        # Match the centered square that FlashHead would see after preprocessing.
        windows.append(_center_square(width, height))
    window_width, window_height = math.ceil(width * _WINDOW_FRACTION), math.ceil(height * _WINDOW_FRACTION)
    for x, y in product((0, width - window_width), (0, height - window_height)):
        window = (x, y, x + window_width, y + window_height)
        if window != (0, 0, width, height) and window not in windows:
            windows.append(window)
    return windows


def _faces_in_window(detector, image: Image.Image, window: CropBox, confidence: float) -> list[FaceBox]:
    left, top, right, bottom = window
    width, height = right - left, bottom - top
    pixels = image if window == (0, 0, image.width, image.height) else image.crop(window)
    detections = detector.process(np.asarray(pixels)).detections or []
    faces = []
    for detection in detections:
        if detection.score[0] < confidence:
            continue
        box = detection.location_data.relative_bounding_box
        x1, y1 = left + box.xmin * width, top + box.ymin * height
        x2, y2 = x1 + box.width * width, y1 + box.height * height
        # A detection clipped at an internal tile boundary may be a partial view of the same face.
        if ((left > 0 and x1 < left) or (right < image.width and x2 > right)
                or (top > 0 and y1 < top) or (bottom < image.height and y2 > bottom)):
            continue
        if x1 < x2 and y1 < y2 and all(math.isfinite(value) for value in (x1, y1, x2, y2)):
            faces.append((x1, y1, x2, y2))
    return faces


def _same_face(first: FaceBox, second: FaceBox) -> bool:
    x1, y1, x2, y2 = first
    a1, b1, a2, b2 = second
    overlap = max(0, min(x2, a2) - max(x1, a1)) * max(0, min(y2, b2) - max(y1, b1))
    union = (x2 - x1) * (y2 - y1) + (a2 - a1) * (b2 - b1) - overlap
    return union > 0 and overlap / union >= _DUPLICATE_IOU


def _detect_faces(image: Image.Image) -> list[FaceBox]:
    # The FlashHead runtime pins MediaPipe 0.10.21, whose full-range detector includes its own model.
    # Lazy import keeps portrait detection off the LiteAvatar and OAC startup paths.
    from mediapipe.python.solutions.face_detection import FaceDetection

    with FaceDetection(model_selection=1, min_detection_confidence=_FULL_IMAGE_CONFIDENCE) as detector:
        faces = _faces_in_window(detector, image, (0, 0, image.width, image.height), _FULL_IMAGE_CONFIDENCE)
        if len(faces) > 1 or (faces and _crop_for_face(image.size, faces[0])[1] == "already_framed"):
            return faces
        for window in _search_windows(*image.size):
            candidates = _faces_in_window(detector, image, window, _WINDOW_CONFIDENCE)
            if len(candidates) > 1:
                return candidates
            if not candidates:
                continue
            candidate = candidates[0]
            if not faces:
                faces.append(candidate)
            elif not _same_face(candidate, faces[0]):
                return [faces[0], candidate]
            elif (_crop_for_face(image.size, faces[0])[1] in {"invalid_box", "face_too_small"}
                  and _crop_for_face(image.size, candidate)[1] in {"reframed", "already_framed"}):
                # A closer view can measure both sides of the same face more accurately.
                faces[0] = candidate
        return faces


def _crop_for_face(size: tuple[int, int], face: FaceBox) -> tuple[CropBox | None, str]:
    width, height = size
    if not all(math.isfinite(coordinate) for coordinate in face):
        return None, "invalid_box"
    left, top, right, bottom = face
    left, top = max(0, left), max(0, top)
    right, bottom = min(width, right), min(height, bottom)
    face_width, face_height = right - left, bottom - top
    if min(face_width, face_height) < _MIN_FACE_PIXELS:
        return None, "face_too_small"

    square_side = min(width, height)
    square_left, square_top = (width - square_side) / 2, (height - square_side) / 2
    center_x, center_y = (left + right) / 2, (top + bottom) / 2
    face_side = max(face_width, face_height)
    if face_side >= square_side:
        return None, "face_exceeds_square"
    margin = 0.04 * square_side
    # FlashHead center-crops to square. Preserve a close portrait that already fits that frame.
    if (face_side >= _MIN_CENTERED_FACE_FRACTION * square_side
            and square_left + margin <= left and right <= square_left + square_side - margin
            and square_top + margin <= top and bottom <= square_top + square_side - margin
            and abs(center_x - width / 2) <= 0.15 * square_side
            and 0.27 * square_side <= center_y - square_top <= 0.68 * square_side):
        return None, "already_framed"

    # Shift the square at the boundary rather than clipping a rectangle and stretching the face.
    side = min(square_side, math.ceil(face_side * _CROP_TO_FACE_RATIO))
    x = min(max(round(center_x - side / 2), 0), width - side)
    y = min(max(round(center_y - _FACE_CENTER_Y * side), 0), height - side)
    return (x, y, x + side, y + side), "reframed"


def frame_session_portrait(image: Image.Image) -> Image.Image:
    """Reframe just one confidently detected face in an EXIF-corrected RGB photo."""
    crop = None
    try:
        faces = _detect_faces(image)
    except Exception as exc:
        faces, status = [], f"detector_error/{type(exc).__name__}"
    else:
        if len(faces) == 1:
            crop, status = _crop_for_face(image.size, faces[0])
        else:
            status = "multiple_faces" if faces else "no_face"
    framed = image.crop(crop) if crop is not None else image
    logger.info("FlashHead portrait framing status={} input={}x{} output={}x{} faces={} reframed={}",
                status, *image.size, *framed.size, len(faces), crop is not None)
    return framed


def frame_session_portrait_overlay(image: Image.Image, manual: bool) -> tuple[Image.Image, PortraitOverlay] | None:
    """Find a square model input and describe where its face belongs on the full local photo."""
    try:
        faces = _detect_faces(image)
    except Exception as exc:
        logger.info("FlashHead portrait overlay status=detector_error/{} input={}x{} faces=0",
                    type(exc).__name__, *image.size)
        return None
    if len(faces) != 1:
        logger.info("FlashHead portrait overlay status={} input={}x{} faces={}",
                    "multiple_faces" if faces else "no_face", *image.size, len(faces))
        return None

    face = faces[0]
    width, height = image.size
    if manual:
        # The desktop already selected this square. Reframing it would invalidate its source mapping.
        if width != height:
            return None
        crop = (0, 0, width, height)
    else:
        crop, status = _crop_for_face(image.size, face)
        if crop is None:
            if status != "already_framed":
                logger.info("FlashHead portrait overlay status={} input={}x{} faces=1", status, width, height)
                return None
            crop = _center_square(width, height)

    left, top, right, bottom = crop
    side = right - left
    x1, y1 = max(left, face[0]), max(top, face[1])
    x2, y2 = min(right, face[2]), min(bottom, face[3])
    face_width, face_height = x2 - x1, y2 - y1
    if min(face_width, face_height) < _MIN_FACE_PIXELS:
        logger.info("FlashHead portrait overlay status=face_too_small input={}x{} faces=1", width, height)
        return None

    mapping: PortraitOverlay = {
        "crop": {"x": left / width, "y": top / height, "width": side / width, "height": side / height},
        "face": {"x": (x1 - left) / side, "y": (y1 - top) / side,
                 "width": face_width / side, "height": face_height / side},
    }
    logger.info("FlashHead portrait overlay status=ready input={}x{} output={}x{} faces=1", width, height, side, side)
    return image.crop(crop), mapping
