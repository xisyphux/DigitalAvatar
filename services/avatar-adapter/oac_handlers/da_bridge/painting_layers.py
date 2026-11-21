"""Prepare the static layers for bounded head and shoulder motion."""

from __future__ import annotations

import base64
from dataclasses import dataclass

import cv2
import numpy as np
from loguru import logger
from scipy.ndimage import distance_transform_edt
from scipy.sparse import coo_matrix, eye
from scipy.sparse.linalg import spsolve

_MAX_SIDE = 768
_MAX_ATLAS_BASE64_BYTES = 512 * 1024
_BACKGROUND_FILL_WIDTH = 22


@dataclass(frozen=True)
class PaintingLayers:
    alpha: np.ndarray
    background: np.ndarray
    background_valid: np.ndarray
    pivot: tuple[float, float]
    shoulders: tuple[tuple[float, float], tuple[float, float]]


def _person_pose(pixels: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    # Pose Full is bundled with the same pinned MediaPipe build as Face Mesh.
    from mediapipe.python.solutions.pose import Pose

    rgb = cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)
    with Pose(static_image_mode=True, model_complexity=1, enable_segmentation=True) as pose:
        result = pose.process(rgb)
    if result.pose_landmarks is None or result.segmentation_mask is None:
        return None
    points = result.pose_landmarks.landmark
    relevant = (points[0], points[11], points[12])
    mask = result.segmentation_mask.astype(np.float32)
    positions = np.array([(p.x * pixels.shape[1], p.y * pixels.shape[0]) for p in relevant])
    visibility = np.array([p.visibility for p in relevant])
    return mask, positions, visibility


def _keep_subject(binary: np.ndarray, nose: np.ndarray) -> np.ndarray:
    _, labels = cv2.connectedComponents(binary)
    x, y = np.round(nose).astype(int)
    label = labels[y, x]
    return (labels == label).astype(np.uint8) if label else np.zeros_like(binary)


def _edge_guided_mask(pixels: np.ndarray, initial: np.ndarray, nose: np.ndarray) -> np.ndarray:
    """Refine the pose outline using the painting's color, including low-luma backgrounds."""
    inner = cv2.distanceTransform(initial, cv2.DIST_L2, 5)
    outer = cv2.distanceTransform(1 - initial, cv2.DIST_L2, 5)
    guide = np.full_like(initial, cv2.GC_BGD)
    guide[(outer < 15) & (initial == 0)] = cv2.GC_PR_BGD
    guide[initial == 1] = cv2.GC_PR_FGD
    guide[inner >= 20] = cv2.GC_FGD
    if not np.any(guide == cv2.GC_FGD) or not np.any(guide == cv2.GC_BGD):
        return np.zeros_like(initial)
    lab = cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB)
    bg_model = np.zeros((1, 65), np.float64)
    fg_model = np.zeros_like(bg_model)
    cv2.grabCut(lab, guide, None, bg_model, fg_model, 3, cv2.GC_INIT_WITH_MASK)
    return _keep_subject(guide & 1, nose)


def _solve_alpha(pixels: np.ndarray, outline: np.ndarray) -> np.ndarray | None:
    # Closed-form matting estimates fractional opacity in a narrow trimap.
    # Levin et al., https://people.csail.mit.edu/alevin/papers/Matting-Levin-Lischinski-Weiss-PAMI.pdf
    inner = cv2.distanceTransform(outline, cv2.DIST_L2, 5)
    outer = cv2.distanceTransform(1 - outline, cv2.DIST_L2, 5)
    sure_foreground = inner >= 6
    unknown = ~(sure_foreground | (outer >= 7))
    count = int(unknown.sum())
    if not 0 < count <= 45_000:
        return None

    height, width = unknown.shape
    unknown_index = np.full((height, width), -1, dtype=np.int32)
    unknown_index[unknown] = np.arange(count)
    center_y, center_x = np.nonzero(cv2.dilate(unknown.astype(np.uint8), np.ones((3, 3), np.uint8)))
    dy, dx = np.mgrid[-1:2, -1:2].reshape(2, 9)
    ys = np.clip(center_y[:, None] + dy, 0, height - 1)
    xs = np.clip(center_x[:, None] + dx, 0, width - 1)
    windows = pixels[ys, xs].astype(np.float64) / 255
    centered = windows - windows.mean(1, keepdims=True)
    covariance = centered.transpose((0, 2, 1)) @ centered
    inverse_covariance = np.linalg.inv(covariance + np.eye(3) * 8e-5)
    laplacian = np.eye(9) - 1 / 9 - centered @ inverse_covariance @ centered.transpose((0, 2, 1))

    indices = unknown_index[ys, xs]
    rows, cols = np.broadcast_arrays(indices[:, :, None], indices[:, None, :])
    use = (rows >= 0) & (cols >= 0)
    laplacian_sparse = coo_matrix((laplacian[use], (rows[use], cols[use])), shape=(count, count)).tocsr()
    rhs = np.zeros(count)
    unknown_in_window = indices >= 0
    known_opacity = sure_foreground[ys, xs].astype(float)
    np.add.at(rhs, indices[unknown_in_window], -(laplacian @ known_opacity[..., None])[..., 0][unknown_in_window])
    regularization = .008
    solution = spsolve(laplacian_sparse + regularization * eye(count), rhs + regularization * outline[unknown])
    if not np.isfinite(solution).all():
        return None
    alpha = sure_foreground.astype(np.float32)
    alpha[unknown] = np.clip(solution, 0, 1)
    alpha[alpha < .013] = 0
    alpha[alpha > .987] = 1
    return alpha


def _static_background(pixels: np.ndarray, alpha: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Extend nearby known background into the old silhouette once."""
    silhouette = alpha > 0
    distances, (near_y, near_x) = distance_transform_edt(silhouette, return_indices=True)
    valid = silhouette & (distances <= _BACKGROUND_FILL_WIDTH)
    fill = np.zeros_like(pixels)
    yy, xx = np.nonzero(valid)
    if yy.size:
        nearest_x, nearest_y = near_x[yy, xx], near_y[yy, xx]
        # Reflect real brushstrokes at the boundary. If the reflection points into another
        # fold of the silhouette, keep the nearest known background sample.
        source_x = (nearest_x + .66 * (nearest_x - xx)).astype(np.float32)
        source_y = (nearest_y + .66 * (nearest_y - yy)).astype(np.float32)
        reflect_index_x = np.clip(np.floor(source_x).astype(int), 0, pixels.shape[1] - 2)
        reflect_index_y = np.clip(np.floor(source_y).astype(int), 0, pixels.shape[0] - 2)
        corners = (
            silhouette[reflect_index_y, reflect_index_x]
            | silhouette[reflect_index_y + 1, reflect_index_x]
            | silhouette[reflect_index_y, reflect_index_x + 1]
            | silhouette[reflect_index_y + 1, reflect_index_x + 1]
        )
        valid_reflect = (
            ~corners & (source_x >= 0) & (source_x < pixels.shape[1] - 1)
            & (source_y >= 0) & (source_y < pixels.shape[0] - 1)
        )
        source_x = np.where(valid_reflect, source_x, nearest_x).astype(np.float32)
        source_y = np.where(valid_reflect, source_y, nearest_y).astype(np.float32)
        # OpenCV remap coordinates are bounded by signed shorts per dimension.
        for start in range(0, yy.size, 16_384):
            region = slice(start, start + 16_384)
            fill[yy[region], xx[region]] = cv2.remap(
                pixels, source_x[region, None], source_y[region, None], cv2.INTER_LINEAR,
            )[:, 0, :]
        # Continue the local background colors through the silhouette before adding reflected
        # high-frequency texture. Reflection alone can repeat bright steps along the hairline.
        unknown_background = cv2.dilate(
            silhouette.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
        )
        restored = cv2.inpaint(pixels, unknown_background, 4, cv2.INPAINT_NS)
        brushstrokes = pixels.astype(np.float32)
        brushstrokes[valid] = fill[valid]
        high_pass = brushstrokes - cv2.GaussianBlur(brushstrokes, (0, 0), 1.4)
        fill[valid] = np.rint(np.clip(restored[valid] + np.clip(high_pass[valid], -15, 15), 0, 255)).astype(np.uint8)
    return fill, valid


def prepare_painting_layers(pixels: np.ndarray, landmarks: np.ndarray) -> PaintingLayers | None:
    """Return calibrated layers for the verified portrait, or retain the mouth-only mode."""
    if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype != np.uint8:
        return None
    height, width = pixels.shape[:2]
    if min(width, height) < 64 or max(width, height) > _MAX_SIDE:
        return None
    if landmarks.ndim != 2 or landmarks.shape[0] < 468 or landmarks.shape[1] != 2:
        return None
    if not np.isfinite(landmarks).all():
        return None

    try:
        pose = _person_pose(pixels)
        if pose is None:
            return None
        probability, positions, visibility = pose
        if probability.shape != (height, width) or not all(
            np.isfinite(values).all() for values in (probability, positions, visibility)
        ):
            return None
        nose, *shoulders = positions
        eye_span = float(np.linalg.norm(landmarks[33] - landmarks[263]))
        forehead, jaw = landmarks[10], landmarks[152]
        if (np.any(visibility < .62) or np.any(positions < 0)
                or np.any(positions >= np.array((width - 1, height - 1)))
                or np.linalg.norm(nose - landmarks[1]) > .62 * eye_span
                or np.linalg.norm(shoulders[0] - shoulders[1]) < 1.08 * eye_span
                or min(s[1] for s in shoulders) < jaw[1] + .10 * eye_span):
            return None
        initial = _keep_subject((probability >= .5).astype(np.uint8), nose)
        if not .12 <= initial.mean() <= .89:
            return None
        outline = _edge_guided_mask(pixels, initial, nose)
        head_bottom = int(np.ceil(min(s[1] for s in shoulders)))
        head_zone = np.s_[:head_bottom, :]
        overlap = np.count_nonzero(outline[head_zone] & initial[head_zone])
        union = np.count_nonzero(outline[head_zone] | initial[head_zone])
        if union == 0 or overlap / union < .80:
            return None
        # A clipped head would reveal a missing source layer when moved away from an image edge.
        margin = max(7, round(eye_span * .11))
        top = min(head_bottom, int(jaw[1]))
        if outline[:margin].any() or outline[:top, :margin].any() or outline[:top, -margin:].any():
            return None
        alpha = _solve_alpha(pixels, outline)
        if alpha is None:
            return None
        reliable = np.round(np.vstack((forehead, landmarks[1], jaw))).astype(int)
        if (np.any(reliable < 0) or np.any(reliable >= np.array((width, height)))
                or np.any(alpha[reliable[:, 1], reliable[:, 0]] < .85)):
            return None
        background, valid = _static_background(pixels, alpha)
        axis_y = min(s[1] for s in shoulders)
        pivot = (float(jaw[0] * .8 + positions[1:, 0].mean() * .2),
                 float(jaw[1] + .60 * (axis_y - jaw[1])))
        left, right = sorted(shoulders, key=lambda point: point[0])
        return PaintingLayers(alpha, background, valid, pivot,
                              ((float(left[0]), float(left[1])), (float(right[0]), float(right[1]))))
    except (ImportError, RuntimeError, ValueError, cv2.error, np.linalg.LinAlgError) as exc:
        logger.info("Painting layers unavailable error={} input={}x{}", type(exc).__name__, width, height)
        return None


def encode_layer_atlas(layers: PaintingLayers) -> str | None:
    """Encode opacity and the fixed background band losslessly for local composition."""
    height, width = layers.alpha.shape
    if min(width, height) < 64 or max(width, height) > _MAX_SIDE:
        return None
    # OpenCV writes RGB from a BGR input. The layer validity mask occupies the green channel.
    atlas = np.zeros((height, width * 2, 3), dtype=np.uint8)
    atlas[:, :width, 2] = np.rint(layers.alpha * 255).astype(np.uint8)
    atlas[:, :width, 1] = layers.background_valid * 255
    atlas[:, width:][layers.background_valid] = layers.background[layers.background_valid]
    ok, png = cv2.imencode(".png", atlas, (cv2.IMWRITE_PNG_COMPRESSION, 6))
    if not ok or (png.size + 2) // 3 * 4 > _MAX_ATLAS_BASE64_BYTES:
        return None
    return base64.b64encode(png.tobytes()).decode("ascii")
