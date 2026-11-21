import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest
from da_bridge import flashhead_portrait_framing as framing
from PIL import Image


def test_small_off_center_face_gets_head_and_shoulders_crop(monkeypatch):
    image = Image.new("RGB", (1024, 720), "blue")
    face = (750, 112, 800, 172)
    image.paste("red", face)
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: [face])

    framed = framing.frame_session_portrait(image)

    assert framed.size == (156, 156)
    y, x = np.nonzero(np.asarray(framed)[:, :, 0])
    assert (len(np.unique(x)), len(np.unique(y))) == (50, 60)
    assert x.mean() / framed.width == pytest.approx(0.5, abs=0.01)
    assert y.mean() / framed.height == pytest.approx(0.43, abs=0.01)


def test_crop_near_photo_edge_shifts_square_without_stretching():
    crop, status = framing._crop_for_face((1024, 720), (950, 650, 1010, 710))

    assert crop == (868, 564, 1024, 720)
    assert status == "reframed"


@pytest.mark.parametrize("faces", [
    [],
    [(100, 100, 190, 190), (330, 300, 430, 400)],
    [(128, 144, 384, 400)],  # clear close face already covered by the center crop
    [(400, 70, 417, 87)],    # insufficient source detail
    [(float("nan"), 20, 80, 80)],
])
def test_keeps_original_composition_when_framing_is_unneeded_or_uncertain(monkeypatch, faces):
    image = Image.new("RGB", (512, 512), "blue")
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: faces)

    assert framing.frame_session_portrait(image) is image


def test_detector_failure_keeps_original_composition(monkeypatch):
    image = Image.new("RGB", (512, 512), "blue")

    def failed_detection(_image):
        raise RuntimeError("detector unavailable")

    monkeypatch.setattr(framing, "_detect_faces", failed_detection)

    assert framing.frame_session_portrait(image) is image


def _detection(window, face, confidence=0.9):
    x, y, right, bottom = window
    left, top, face_right, face_bottom = face
    box = SimpleNamespace(xmin=(left - x) / (right - x), ymin=(top - y) / (bottom - y),
                          width=(face_right - left) / (right - x), height=(face_bottom - top) / (bottom - y))
    return SimpleNamespace(location_data=SimpleNamespace(relative_bounding_box=box), score=[confidence])


def _mock_detector(monkeypatch, scans):
    calls = []
    initialized = []

    class FakeDetector:
        def __init__(self, **config):
            initialized.append(config)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def process(self, pixels):
            scan = len(calls)
            calls.append(pixels.shape[:2])
            return SimpleNamespace(detections=scans.get(scan, []))

    module = ModuleType("mediapipe.python.solutions.face_detection")
    module.FaceDetection = FakeDetector
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return initialized, calls


def test_center_square_detection_maps_back_and_merges_window_hit(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    face = (730, 124, 772, 166)
    image.paste("red", face)
    initialized, calls = _mock_detector(monkeypatch, {
        1: [_detection((224, 0, 800, 576), face)],
        4: [_detection((409, 0, 1024, 346), (729, 123, 773, 167))],
    })

    framed = framing.frame_session_portrait(image)

    assert framed.size == (110, 110)
    assert len(initialized) == 1
    assert calls == [(576, 1024), (576, 576), (346, 615), (346, 615), (346, 615), (346, 615)]
    assert np.count_nonzero(np.asarray(framed)[:, :, 0]) == 42 * 42


def test_detects_off_center_face_from_overlapping_window(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    face = (884, 90, 912, 118)
    _mock_detector(monkeypatch, {4: [_detection((409, 0, 1024, 346), face)]})

    assert framing.frame_session_portrait(image).size == (73, 73)


@pytest.mark.parametrize("second_visible", [False, True])
def test_window_can_upgrade_tiny_duplicate_without_hiding_another_face(monkeypatch, second_visible):
    image = Image.new("RGB", (1024, 576), "blue")
    scans = {
        0: [_detection((0, 0, 1024, 576), (790, 120, 813, 143))],
        4: [_detection((409, 0, 1024, 346), (789, 119, 815, 145))],
    }
    if second_visible:
        scans[5] = [_detection((409, 230, 1024, 576), (870, 420, 910, 460))]
    _mock_detector(monkeypatch, scans)

    framed = framing.frame_session_portrait(image)

    if second_visible:
        assert framed is image
    else:
        assert framed.size == (68, 68)


def test_second_face_visible_only_in_a_window_keeps_original(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    first = (140, 150, 193, 207)
    second = (884, 90, 912, 118)
    _mock_detector(monkeypatch, {
        0: [_detection((0, 0, 1024, 576), first)],
        4: [_detection((409, 0, 1024, 346), second)],
    })

    assert framing.frame_session_portrait(image) is image


def test_window_detections_require_higher_confidence(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    _mock_detector(monkeypatch, {4: [_detection((409, 0, 1024, 346), (884, 90, 912, 118), 0.62)]})

    assert framing.frame_session_portrait(image) is image


def test_close_portrait_needs_only_a_full_image_scan(monkeypatch):
    image = Image.new("RGB", (512, 512), "blue")
    _, calls = _mock_detector(monkeypatch, {0: [_detection((0, 0, 512, 512), (128, 144, 384, 400))]})

    assert framing.frame_session_portrait(image) is image
    assert calls == [(512, 512)]


def test_overlay_maps_exact_square_to_non_square_source(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    face = (730, 124, 772, 166)
    image.paste("red", face)
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: [face])

    result = framing.frame_session_portrait_overlay(image, False)

    assert result is not None
    patch, overlay = result
    assert patch.size == (110, 110)
    assert overlay["crop"] == pytest.approx({"x": 696 / 1024, "y": 98 / 576,
                                             "width": 110 / 1024, "height": 110 / 576})
    assert overlay["face"] == pytest.approx({"x": 34 / 110, "y": 26 / 110,
                                             "width": 42 / 110, "height": 42 / 110})
    assert np.count_nonzero(np.asarray(patch)[:, :, 0]) == 42 * 42


def test_overlay_close_face_uses_the_model_center_square(monkeypatch):
    image = Image.new("RGB", (800, 540), "blue")
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: [(280, 130, 520, 370)])

    result = framing.frame_session_portrait_overlay(image, False)

    assert result is not None
    patch, overlay = result
    assert patch.size == (540, 540)
    assert overlay["crop"] == pytest.approx({"x": 130 / 800, "y": 0, "width": 540 / 800, "height": 1})
    assert overlay["face"] == pytest.approx({"x": 150 / 540, "y": 130 / 540,
                                             "width": 240 / 540, "height": 240 / 540})


def test_overlay_manual_square_stays_in_place_even_for_offset_face(monkeypatch):
    image = Image.new("RGB", (512, 512), "blue")
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: [(470, 60, 524, 124)])

    result = framing.frame_session_portrait_overlay(image, True)

    assert result is not None
    patch, overlay = result
    assert patch.size == (512, 512)
    assert overlay["crop"] == {"x": 0, "y": 0, "width": 1, "height": 1}
    assert overlay["face"] == pytest.approx({"x": 470 / 512, "y": 60 / 512,
                                             "width": 42 / 512, "height": 64 / 512})


def _record_face(box, eyes):
    return framing.SceneFace(box, eyes, np.empty((0, 2)))


def test_scene_letterboxes_complete_original_and_keeps_face_source_coordinates(monkeypatch):
    image = Image.new("RGB", (800, 400), "blue")
    image.paste("red", (0, 0, 50, 50))
    image.paste("yellow", (750, 350, 800, 400))
    selected = (240, 100, 320, 180)
    monkeypatch.setattr(framing, "_scene_faces", lambda _image, _region: ([selected], None))
    monkeypatch.setattr(framing, "_confirm_scene_face", lambda _image, face: (_record_face(face, 50), False))

    result = framing.frame_session_portrait_scene(image, None)

    assert result is not None
    canvas, metadata = result
    assert canvas.size == (512, 512)
    assert canvas.getpixel((0, 128)) == (255, 0, 0)
    assert canvas.getpixel((511, 383)) == (255, 255, 0)
    assert metadata["crop"] == {"x": 0, "y": 0, "width": 1, "height": 1}
    assert metadata["face"] == pytest.approx({"x": 0.3, "y": 0.25, "width": 0.1, "height": 0.2})
    assert metadata["source"] == {"x": 0, "y": 0.25, "width": 1, "height": 0.5}
    assert "regions" not in metadata


@pytest.mark.parametrize(("image_size", "canvas_size", "box"), [
    ((800, 400), (512, 512), (0, 128, 512, 384)),
    ((400, 800), (512, 512), (128, 0, 384, 512)),
    ((400, 400), (512, 512), (0, 0, 512, 512)),
    ((1200, 600), (640, 384), (0, 32, 640, 352)),
    ((4096, 1), (512, 512), (0, 255, 512, 256)),
])
def test_whole_scene_maximizes_uncropped_photo_without_face_checks(monkeypatch, image_size, canvas_size, box):
    def unexpected_face(*_args, **_kwargs):
        pytest.fail("whole scene must bypass face detection and verification")

    monkeypatch.setattr(framing, "_detect_faces", unexpected_face)
    monkeypatch.setattr(framing, "verify_scene_face", unexpected_face)
    image = Image.new("RGB", image_size, "blue")
    width, height = image.size
    marker_width, marker_height = max(1, width // 10), max(1, height // 10)
    image.paste("red", (0, 0, marker_width, marker_height))
    image.paste("yellow", (width - marker_width, height - marker_height, width, height))

    canvas, mapping = framing.frame_session_whole_scene(image, canvas_size=canvas_size)

    assert canvas.size == canvas_size
    left, top, right, bottom = box
    model_width, model_height = canvas_size
    assert mapping == {
        "crop": {"x": 0, "y": 0, "width": 1, "height": 1},
        "source": {"x": left / model_width, "y": top / model_height,
                   "width": (right - left) / model_width, "height": (bottom - top) / model_height},
    }
    assert canvas.getpixel((left, top)) == (255, 0, 0)
    assert canvas.getpixel((right - 1, bottom - 1)) == (255, 255, 0)
    assert canvas.getpixel((0, 0)) == canvas.getpixel((left, top))
    assert canvas.getpixel((model_width - 1, model_height - 1)) == canvas.getpixel((right - 1, bottom - 1))


def test_scene_rejects_face_too_small_after_full_image_scaling(monkeypatch):
    image = Image.new("RGB", (1024, 576), "blue")
    selected = (250, 132, 310, 190)
    monkeypatch.setattr(framing, "_scene_faces", lambda _image, _region: ([selected], None))
    monkeypatch.setattr(framing, "_confirm_scene_face", lambda _image, face: (_record_face(face, 38), False))

    assert framing.frame_session_portrait_scene(image, None) is None


@pytest.mark.parametrize("distant_face", [False, True])
def test_scene_hint_maps_to_source_and_checks_for_other_faces(monkeypatch, distant_face):
    image = Image.new("RGB", (800, 400), "blue")
    selected = (430, 90, 490, 170)
    scans = []

    def detect(photo, *, check_close_windows):
        assert check_close_windows
        scans.append(photo.size)
        if photo.size == (200, 250):
            return [(30, 40, 90, 120)]
        return [selected, (100, 100, 150, 170)] if distant_face else [selected]

    monkeypatch.setattr(framing, "_detect_faces", detect)

    boxes, hinted = framing._scene_faces(image, (0.5, 0.125, 0.25, 0.625))

    assert scans == [(200, 250), (800, 400)]
    assert boxes == ([selected, (100, 100, 150, 170)] if distant_face else [selected])
    assert hinted == [selected]


@pytest.mark.parametrize("third_verified", [False, True])
def test_scene_independently_verifies_coarse_faces_before_checking_uniqueness(monkeypatch, third_verified):
    image = Image.new("RGB", (800, 400), "blue")
    real = (120, 90, 240, 190)
    false = (320, 180, 460, 330)
    third = (540, 100, 690, 210)
    checked = []

    def confirm(_image, face):
        checked.append(face)
        return (_record_face(face, 50), False) if face == real or (face == third and third_verified) else (None, False)

    monkeypatch.setattr(framing, "_scene_faces", lambda _image, _region: ([real, false, third], None))
    monkeypatch.setattr(framing, "_confirm_scene_face", confirm)

    result = framing.frame_session_portrait_scene(image, None)

    assert (result is None) == third_verified
    assert checked == [real, false, third]


def test_scene_hint_never_selects_a_verified_face_outside_the_hint(monkeypatch):
    image = Image.new("RGB", (800, 400), "blue")
    hinted = (500, 100, 620, 220)
    outside = (120, 100, 240, 220)
    monkeypatch.setattr(framing, "_scene_faces", lambda _image, _region: ([hinted, outside], [hinted]))
    monkeypatch.setattr(framing, "_confirm_scene_face",
                        lambda _image, face: (_record_face(face, 55), False) if face == outside else (None, False))

    assert framing.frame_session_portrait_scene(image, (0.6, 0.2, 0.3, 0.4)) is None


def test_scene_rejects_multiple_mesh_faces_even_if_another_candidate_confirms(monkeypatch):
    image = Image.new("RGB", (800, 400), "blue")
    confirmed = (130, 120, 240, 240)
    ambiguous = (540, 120, 640, 235)
    monkeypatch.setattr(framing, "_scene_faces", lambda _image, _region: ([confirmed, ambiguous], None))
    monkeypatch.setattr(framing, "_confirm_scene_face",
                        lambda _image, face: (_record_face(face, 55), False) if face == confirmed else (None, True))

    assert framing.frame_session_portrait_scene(image, None) is None


@pytest.mark.parametrize("mesh_case", ["one", "none", "two", "wrong_box", "bad_geometry"])
def test_scene_face_requires_matching_independent_landmarks(monkeypatch, mesh_case):
    image = Image.new("RGB", (800, 400), "blue")
    selected = (240, 100, 320, 180)
    crop, _ = framing._crop_for_face(image.size, selected)
    assert crop is not None
    left, top, right, _ = crop
    side = right - left
    landmarks = [(0.5, 0.5)] * 468
    points = {33: (260, 126), 263: (300, 126), 1: (280, 144), 13: (280, 156),
              10: (280, 100), 152: (280, 180), 234: (242, 138), 454: (318, 138)}
    if mesh_case == "wrong_box":
        points = {key: (x + 80, y) for key, (x, y) in points.items()}
    if mesh_case == "bad_geometry":
        points[13] = (280, 110)
    for index, (x, y) in points.items():
        landmarks[index] = ((x - left) / side, (y - top) / side)
    meshes = [] if mesh_case == "none" else [landmarks] * (2 if mesh_case == "two" else 1)
    monkeypatch.setattr(framing, "_mesh_landmarks", lambda _image: meshes)

    result, multiple = framing._confirm_scene_face(image, selected)

    assert multiple is (mesh_case == "two")
    if mesh_case == "one":
        assert result is not None and result.eye_span == pytest.approx(40)
        assert result.landmarks[13] == pytest.approx((280, 156))
    else:
        assert result is None
