import base64

import cv2
import numpy as np
from da_bridge import painting_layers as layers


def _figure():
    height, width = 240, 190
    yy, xx = np.mgrid[:height, :width]
    original = np.stack((86 + xx * .2, 93 + yy * .18, 95 + xx * .24), axis=2).astype(np.uint8)
    shape = np.zeros((height, width), dtype=np.uint8)
    cv2.ellipse(shape, (95, 73), (36, 54), 0, 0, 360, 255, -1)
    cv2.ellipse(shape, (93, 180), (63, 78), 0, 0, 360, 255, -1)
    opacity = cv2.GaussianBlur(shape / 255.0, (7, 7), 1.2)
    person = np.stack((39 + yy * .18, 37 + xx * .14, 67 + yy * .12), axis=2).astype(np.uint8)
    original = np.rint(original * (1 - opacity[..., None]) + person * opacity[..., None]).astype(np.uint8)
    landmarks = np.broadcast_to((95.0, 69.0), (468, 2)).copy()
    landmarks[[10, 33, 263, 152]] = [[94, 39], [80, 60], [111, 59], [94, 98]]
    pose = (opacity, np.array([[95.0, 69.0], [49, 133], [144, 137]]), np.ones(3))
    return original, landmarks, pose


def test_layer_atlas_keeps_fractional_foreground_and_limited_background_fill(monkeypatch):
    pixels, landmarks, pose = _figure()
    monkeypatch.setattr(layers, "_person_pose", lambda image: pose)

    prepared = layers.prepare_painting_layers(pixels, landmarks)
    assert prepared is not None
    assert prepared.shoulders == ((49., 133.), (144., 137.))
    assert prepared.alpha[69, 95] == 1
    assert prepared.alpha[20, 20] == 0
    assert np.count_nonzero((prepared.alpha > 0) & (prepared.alpha < 1)) > 100
    assert np.any(prepared.background_valid)
    silhouette = (prepared.alpha > 0).astype(np.uint8)
    nearest_background = cv2.distanceTransform(silhouette, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    assert np.all(nearest_background[prepared.background_valid] <= 22)
    assert not np.any(prepared.background[~prepared.background_valid])
    assert not np.any(prepared.background_valid[prepared.alpha == 0])

    atlas = layers.encode_layer_atlas(prepared)
    assert atlas is not None and len(atlas) <= 512 * 1024
    decoded = cv2.imdecode(np.frombuffer(base64.b64decode(atlas), np.uint8), cv2.IMREAD_COLOR)
    width = pixels.shape[1]
    assert decoded.shape == (pixels.shape[0], width * 2, 3)
    np.testing.assert_array_equal(decoded[:, :width, 2], np.rint(prepared.alpha * 255).astype(np.uint8))
    np.testing.assert_array_equal(decoded[:, :width, 1] > 0, prepared.background_valid)
    np.testing.assert_array_equal(decoded[:, width:], prepared.background)


def test_rejects_pose_that_does_not_match_face_or_lacks_reliable_shoulders(monkeypatch):
    pixels, landmarks, (alpha, points, visibility) = _figure()
    monkeypatch.setattr(layers, "_person_pose", lambda image: (alpha, points + np.array([27, 0]), visibility))
    assert layers.prepare_painting_layers(pixels, landmarks) is None
    monkeypatch.setattr(layers, "_person_pose", lambda image: (alpha, points, np.array([1., .59, 1.])))
    assert layers.prepare_painting_layers(pixels, landmarks) is None


def test_rejects_clipped_head_and_sparse_or_nonfinite_input(monkeypatch):
    pixels, landmarks, (alpha, points, visibility) = _figure()
    plugged = alpha.copy()
    plugged[:45, 77:114] = 1
    pixels[:45, 77:114] = pixels[49, 95]
    monkeypatch.setattr(layers, "_person_pose", lambda image: (plugged, points, visibility))
    assert layers.prepare_painting_layers(pixels, landmarks) is None

    monkeypatch.setattr(layers, "_person_pose", lambda image: (alpha * .05, points, visibility))
    assert layers.prepare_painting_layers(pixels, landmarks) is None
    landmarks[0] = [np.nan, 0]
    assert layers.prepare_painting_layers(pixels, landmarks) is None
