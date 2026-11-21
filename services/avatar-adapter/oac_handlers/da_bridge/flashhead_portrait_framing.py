"""Framing and verification for uploaded FlashHead portraits."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import product
from typing import NotRequired, TypedDict

import numpy as np
from loguru import logger
from PIL import Image

FaceBox = tuple[float, float, float, float]  # left, top, right, bottom in source pixels
CropBox = tuple[int, int, int, int]
FaceRegion = tuple[float, float, float, float]  # normalized x, y, width, height
_MIN_FACE_PIXELS = 24
_MIN_CENTERED_FACE_FRACTION = 0.32
_CROP_TO_FACE_RATIO = 2.6
_FACE_CENTER_Y = 0.43
_FULL_IMAGE_CONFIDENCE = 0.55
_WINDOW_CONFIDENCE = 0.65
_WINDOW_FRACTION = 0.60
_DUPLICATE_IOU = 0.4
_MODEL_SIDE = 512
_MIN_SOURCE_EYE_SPAN = 16
_MIN_MODEL_EYE_SPAN = 24
_MAX_SCENE_FACE_CANDIDATES = 4


class OverlayRectangle(TypedDict):
    x: float
    y: float
    width: float
    height: float


class PortraitOverlay(TypedDict):
    crop: OverlayRectangle
    face: OverlayRectangle


class PaintingLayerGeometry(TypedDict):
    atlas: str
    width: int
    height: int
    pivot_x: float
    pivot_y: float
    shoulder_y: float


class WholeScene(TypedDict):
    crop: OverlayRectangle
    source: OverlayRectangle


class PortraitScene(WholeScene):
    face: OverlayRectangle
    regions: NotRequired[list[OverlayRectangle]]
    layers: NotRequired[PaintingLayerGeometry]


@dataclass(frozen=True)
class SceneFace:
    box: FaceBox
    eye_span: float
    landmarks: np.ndarray


def scene_geometry(size: tuple[int, int], face: FaceBox, source: OverlayRectangle) -> PortraitScene:
    width, height = size
    x1, y1, x2, y2 = face
    return {
        "crop": {"x": 0, "y": 0, "width": 1, "height": 1},
        "face": {"x": x1 / width, "y": y1 / height, "width": (x2 - x1) / width, "height": (y2 - y1) / height},
        "source": source,
    }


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


def _detect_faces(image: Image.Image, *, check_close_windows: bool = False) -> list[FaceBox]:
    # The FlashHead runtime pins MediaPipe 0.10.21, whose full-range detector includes its own model.
    # Lazy import keeps portrait detection off the LiteAvatar and OAC startup paths.
    from mediapipe.python.solutions.face_detection import FaceDetection

    with FaceDetection(model_selection=1, min_detection_confidence=_FULL_IMAGE_CONFIDENCE) as detector:
        faces = _faces_in_window(detector, image, (0, 0, image.width, image.height), _FULL_IMAGE_CONFIDENCE)
        if len(faces) > _MAX_SCENE_FACE_CANDIDATES:
            return faces
        if not check_close_windows and (len(faces) > 1 or (faces
                and _crop_for_face(image.size, faces[0])[1] == "already_framed")):
            return faces
        for window in _search_windows(*image.size):
            candidates = _faces_in_window(detector, image, window, _WINDOW_CONFIDENCE)
            if not check_close_windows and len(candidates) > 1:
                return candidates
            existing = len(faces)
            matched = set()
            for candidate in candidates:
                index = next((i for i in range(existing) if i not in matched and _same_face(candidate, faces[i])), None)
                if index is None:
                    faces.append(candidate)
                    continue
                matched.add(index)
                if (_crop_for_face(image.size, faces[index])[1] in {"invalid_box", "face_too_small"}
                        and _crop_for_face(image.size, candidate)[1] in {"reframed", "already_framed"}):
                    # A closer view can measure both sides of the same face more accurately.
                    faces[index] = candidate
            if len(faces) > (_MAX_SCENE_FACE_CANDIDATES if check_close_windows else 1):
                return faces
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


def _scene_faces(image: Image.Image, region: FaceRegion | None) -> tuple[list[FaceBox], list[FaceBox] | None]:
    if region is None:
        return _detect_faces(image, check_close_windows=True), None

    x, y, width, height = region
    left, top = math.floor(x * image.width), math.floor(y * image.height)
    right = min(image.width, math.ceil((x + width) * image.width))
    bottom = min(image.height, math.ceil((y + height) * image.height))
    if min(right - left, bottom - top) < _MIN_FACE_PIXELS:
        return [], []
    if (left, top, right, bottom) == (0, 0, *image.size):
        faces = _detect_faces(image, check_close_windows=True)
        return faces, faces
    matches = _detect_faces(image.crop((left, top, right, bottom)), check_close_windows=True)
    hinted = [(x1 + left, y1 + top, x2 + left, y2 + top) for x1, y1, x2, y2 in matches]
    if not hinted or len(hinted) > _MAX_SCENE_FACE_CANDIDATES:
        return hinted, hinted

    # A hint helps locate the face, but the full-frame model cannot select one person in a group.
    full = _detect_faces(image, check_close_windows=True)
    if len(full) > _MAX_SCENE_FACE_CANDIDATES:
        return full, hinted
    candidates = hinted.copy()
    for face in full:
        if not any(_same_face(face, selected) for selected in hinted):
            candidates.append(face)
    return candidates, hinted


def _mesh_landmarks(image: Image.Image) -> list[list[tuple[float, float]]]:
    from mediapipe.python.solutions.face_mesh import FaceMesh

    pixels = np.asarray(image.resize((384, 384), Image.Resampling.LANCZOS))
    with FaceMesh(static_image_mode=True, max_num_faces=2, refine_landmarks=False,
                  min_detection_confidence=0.7, min_tracking_confidence=0.7) as mesh:
        detected = mesh.process(pixels).multi_face_landmarks or []
    return [[(point.x, point.y) for point in face.landmark] for face in detected]


def _confirm_scene_face(
    image: Image.Image, face: FaceBox,
) -> tuple[SceneFace | None, bool]:
    crop, status = _crop_for_face(image.size, face)
    if crop is None:
        if status != "already_framed":
            return None, False
        crop = _center_square(*image.size)
    left, top, right, _ = crop
    side = right - left
    landmarks = _mesh_landmarks(image.crop(crop))
    if len(landmarks) != 1:
        return None, len(landmarks) > 1

    points = np.asarray(landmarks[0])
    eye_left, eye_right = points[33], points[263]
    eye_axis = eye_right - eye_left
    eye_span = float(np.linalg.norm(eye_axis))
    if not math.isfinite(eye_span) or eye_span * side < _MIN_SOURCE_EYE_SPAN or eye_axis[0] <= 0:
        return None, False
    eye_center = (eye_left + eye_right) / 2
    down = np.array([-eye_axis[1], eye_axis[0]]) / eye_span
    nose, lips = points[1], points[13]
    along = eye_axis / eye_span
    nose_x = float((nose - eye_center) @ along / eye_span)
    lips_x = float((lips - eye_center) @ along / eye_span)
    nose_y = float((nose - eye_center) @ down / eye_span)
    lips_y = float((lips - eye_center) @ down / eye_span)
    if not (abs(nose_x) <= 0.65 and abs(lips_x) <= 0.65
            and 0.14 <= nose_y <= 0.8 and nose_y + 0.12 <= lips_y <= 1.35):
        return None, False

    # Compare an independently estimated face oval against the detector before trusting the hint.
    oval = points[[10, 152, 234, 454]] * side
    if not np.isfinite(oval).all():
        return None, False
    min_x, min_y = oval.min(axis=0)
    max_x, max_y = oval.max(axis=0)
    verified = (max(0.0, min_x + left), max(0.0, min_y + top),
                min(image.width, max_x + left), min(image.height, max_y + top))
    if not _same_face(face, verified):
        return None, False
    return SceneFace(verified, eye_span * side, points * side + np.array((left, top))), False


def verify_scene_face(
    image: Image.Image, region: FaceRegion | None, *, output_side: int, renderer: str,
) -> SceneFace | None:
    """Find one independently verified face in the source image, constrained by an optional hint."""
    try:
        faces, hinted = _scene_faces(image, region)
        confirmed: list[SceneFace] = []
        multiple = len(faces) > _MAX_SCENE_FACE_CANDIDATES
        if not multiple:
            for candidate in faces:
                result, multiple = _confirm_scene_face(image, candidate)
                if result is not None and not any(_same_face(result.box, other.box) for other in confirmed):
                    confirmed.append(result)
                if multiple or len(confirmed) > 1:
                    multiple = True
                    break
    except Exception as exc:
        logger.info("{} portrait scene status=detector_error/{} input={}x{}",
                    renderer, type(exc).__name__, *image.size)
        return None
    if multiple or len(confirmed) != 1:
        if multiple:
            reason = "multiple_faces"
        else:
            reason = "face_not_confirmed" if faces else "no_face"
        logger.info("{} portrait scene status={} input={}x{} faces={}", renderer, reason, *image.size, len(faces))
        return None

    face = confirmed[0]
    image_width, image_height = image.size
    x1, y1, x2, y2 = face.box
    if region is not None and hinted is not None:
        x, y, width, height = region
        center_x, center_y = (x1 + x2) / (2 * image_width), (y1 + y2) / (2 * image_height)
        if not (x <= center_x <= x + width and y <= center_y <= y + height
                and any(_same_face(face.box, selected) for selected in hinted)):
            logger.info("{} portrait scene status=hint_not_confirmed input={}x{} faces=1", renderer, *image.size)
            return None
    if face.eye_span * output_side / max(image.size) < _MIN_MODEL_EYE_SPAN:
        logger.info("{} portrait scene status=face_too_small input={}x{} faces=1", renderer, *image.size)
        return None
    return face


def _contain_for_model(image: Image.Image, canvas_size: tuple[int, int]) -> tuple[Image.Image, OverlayRectangle]:
    canvas_width, canvas_height = canvas_size
    scale = min(canvas_width / image.width, canvas_height / image.height)
    # Extremely tall or wide images still need at least one pixel along the short axis.
    width = max(1, round(image.width * scale))
    height = max(1, round(image.height * scale))
    contained = image.resize((width, height), Image.Resampling.LANCZOS)
    left, top = (canvas_width - width) // 2, (canvas_height - height) // 2
    pixels = np.pad(np.asarray(contained), ((top, canvas_height - height - top),
                    (left, canvas_width - width - left), (0, 0)), mode="edge")
    return Image.fromarray(pixels), {
        "x": left / canvas_width, "y": top / canvas_height,
        "width": width / canvas_width, "height": height / canvas_height,
    }


def frame_session_whole_scene(
    image: Image.Image, *, canvas_size: tuple[int, int],
) -> tuple[Image.Image, WholeScene]:
    """Contain the complete photo in the loaded model canvas without selecting a face."""
    canvas, source = _contain_for_model(image, canvas_size)
    logger.info("FlashHead whole scene input={}x{} canvas={}x{} content={}x{}",
                *image.size, *canvas_size, round(source["width"] * canvas.width),
                round(source["height"] * canvas.height))
    return canvas, {"crop": {"x": 0, "y": 0, "width": 1, "height": 1}, "source": source}


def frame_session_portrait_scene(
    image: Image.Image, region: FaceRegion | None,
) -> tuple[Image.Image, PortraitScene] | None:
    """Fit a verified scene into FlashHead's square input."""
    face = verify_scene_face(image, region, output_side=_MODEL_SIDE, renderer="FlashHead")
    if face is None:
        return None
    canvas, source = _contain_for_model(image, (_MODEL_SIDE, _MODEL_SIDE))
    logger.info("FlashHead portrait scene status=ready input={}x{} content={}x{} faces=1", *image.size,
                round(source["width"] * _MODEL_SIDE), round(source["height"] * _MODEL_SIDE))
    return canvas, scene_geometry(image.size, face.box, source)
