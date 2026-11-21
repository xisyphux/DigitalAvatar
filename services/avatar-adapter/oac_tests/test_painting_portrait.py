import threading

import cv2
import numpy as np
import pytest
from da_bridge import painting_portrait as painting
from da_bridge.flashhead_portrait_framing import SceneFace
from da_bridge.painting_processor import PaintingProcessor
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessorCallbacks
from PIL import Image


def _landmarks() -> np.ndarray:
    points = np.zeros((468, 2), dtype=float)
    oval = np.linspace(-np.pi / 2, 3 * np.pi / 2, len(painting._FACE_OVAL), endpoint=False)
    points[list(painting._FACE_OVAL)] = np.column_stack((120 + 50 * np.cos(oval), 120 + 70 * np.sin(oval)))
    ellipse_x = np.linspace(-1, 1, len(painting.MOUTH_TOP))
    ellipse_y = np.sqrt(1 - ellipse_x ** 2)
    points[list(painting.MOUTH_TOP)] = np.column_stack((120 + 16 * ellipse_x, 150 - ellipse_y))
    points[list(painting.MOUTH_BOTTOM)] = np.column_stack((120 + 16 * ellipse_x, 150 + ellipse_y))
    points[[61, 291]] = ((102, 150), (138, 150))
    for center, (upper, lower) in zip((97, 143), painting.EYE_CONTOURS, strict=True):
        ellipse_x = np.linspace(-1, 1, len(upper))
        ellipse_y = np.sqrt(1 - ellipse_x ** 2)
        points[list(upper)] = np.column_stack((center + 11 * ellipse_x, 97 - 3 * ellipse_y))
        points[list(lower)] = np.column_stack((center + 11 * ellipse_x, 97 + 3 * ellipse_y))
    return points


def _pixels(width: int = 240, height: int = 220) -> np.ndarray:
    y, x = np.indices((height, width))
    return np.stack(((x + y) % 233, (x * 2 + y) % 233, (x + y * 2) % 233), axis=2).astype(np.uint8)


def test_only_face_features_change_and_blink_preserves_mouth():
    reference = _pixels()
    landmarks = _landmarks()
    portrait = painting.PaintingPortrait(reference, landmarks)
    quiet = portrait.render(np.zeros(3), 0.0)
    speech = portrait.render(np.array((.88, .2, .1)), 0.0)
    blink = portrait.render(np.zeros(3), 1.74)

    assert quiet is reference and not reference.flags.writeable
    assert np.any(speech != reference) and np.any(blink != reference)
    assert np.all(speech[:115] == reference[:115])
    assert np.all(blink[115:] == reference[115:])
    oval = np.zeros(reference.shape[:2], dtype=np.uint8)
    cv2.fillPoly(oval, [np.rint(landmarks[list(painting._FACE_OVAL)]).astype(np.int32)], 1)
    assert np.all(speech[oval == 0] == reference[oval == 0])
    assert np.all(blink[oval == 0] == reference[oval == 0])


def test_geometry_preserves_exact_odd_image_except_bottom_edge(monkeypatch):
    image = Image.fromarray(_pixels(240, 221))
    region = (.25, .1, .60, .85)

    def verify(source, hint, *, output_side, renderer):
        assert source is image and hint == region and output_side == 240 and renderer == "Painting"
        return SceneFace((70, 50, 170, 190), 46.0, _landmarks())

    monkeypatch.setattr(painting, "verify_scene_face", verify)
    portrait, mapping = painting.prepare_painting_portrait(image, region)

    assert mapping is not None
    assert mapping["crop"] == {"x": 0, "y": 0, "width": 1, "height": 1}
    assert mapping["source"] == {"x": 0, "y": 0, "width": 1, "height": 221 / 222}
    assert mapping["face"]["x"] == pytest.approx(70 / 240)
    assert len(mapping["regions"]) == 3
    np.testing.assert_array_equal(portrait.pixels[:-1, :, ::-1], np.asarray(image))
    np.testing.assert_array_equal(portrait.pixels[-1], portrait.pixels[-2])

    covered = np.zeros(portrait.pixels.shape[:2], dtype=bool)
    for region in mapping["regions"]:
        x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
        assert 0 <= x < x + width <= 1 and 0 <= y < y + height <= 1
        covered[round(y * 221):round((y + height) * 221), round(x * 240):round((x + width) * 240)] = True
    frame = portrait.render(np.array((.88, .2, .1)), 1.74)
    assert not covered[115:125].any()
    assert not covered[-1].any()
    np.testing.assert_array_equal(frame[~covered], portrait.pixels[~covered])


def test_motion_region_is_the_minimal_bbox_for_mask_inside_unpadded_image():
    patch = painting._LocalPatch(_pixels(24, 24), np.array((19, 19)), np.array((1, 0)), 5, 5)
    patch._mask = np.zeros(patch.x.shape, dtype=bool)
    patch._mask[3:5, 1:4] = True
    patch._mask[-1, -1] = True  # right-bottom encoder padding outside the displayed 23×23 content

    assert patch.motion_region(23, 23) == {
        "x": 15 / 23, "y": 17 / 23, "width": 3 / 23, "height": 2 / 23,
    }


def test_source_dimensions_capped_at_768_with_no_upscaling(monkeypatch):
    image = Image.fromarray(_pixels(960, 880))
    monkeypatch.setattr(painting, "verify_scene_face",
                        lambda *_args, **_kwargs: SceneFace((280, 200, 680, 760), 184, _landmarks() * 4))
    portrait, mapping = painting.prepare_painting_portrait(image, None)

    assert mapping is not None
    assert portrait.pixels.shape == (704, 768, 3)
    assert mapping["source"] == {"x": 0, "y": 0, "width": 1, "height": 1}


def test_missing_trusted_face_uses_static_cpu_frames(monkeypatch):
    monkeypatch.setattr(painting, "verify_scene_face", lambda *_args, **_kwargs: None)
    portrait, mapping = painting.prepare_painting_portrait(Image.new("RGB", (600, 800)), None)

    assert mapping is None
    assert portrait.render(np.ones(3), 1.74) is portrait.pixels


def test_inactive_region_is_skipped_and_missing_all_geometry_falls_back_to_static(monkeypatch):
    image = Image.fromarray(_pixels())
    monkeypatch.setattr(painting, "verify_scene_face",
                        lambda *_args, **_kwargs: SceneFace((70, 50, 170, 190), 46, _landmarks()))
    mask_face = painting._LocalPatch.clip_to_face

    def skip_eyes(patch, oval):
        if isinstance(patch, painting._MouthPatch):
            mask_face(patch, oval)

    monkeypatch.setattr(painting._LocalPatch, "clip_to_face", skip_eyes)
    _, geometry = painting.prepare_painting_portrait(image, None)
    assert geometry is not None and len(geometry["regions"]) == 1

    monkeypatch.setattr(painting._LocalPatch, "clip_to_face", lambda *_args: None)
    portrait, geometry = painting.prepare_painting_portrait(image, None)
    assert geometry is None
    assert portrait.render(np.ones(3), 1.74) is portrait.pixels


def test_waveform_silence_and_nasal_closure_do_not_open_like_a_vowel():
    driver = painting.WaveformMouth(16000)
    time = np.arange(640) / 16000
    vowel = .12 * np.sin(2 * np.pi * 870 * time)
    nasal = .011 * np.sin(2 * np.pi * 260 * time)
    silence = np.zeros_like(time)

    assert not driver.update(silence).any()
    open_mouth = driver.update(vowel)[0]
    for _ in range(3):
        close_mouth = driver.update(nasal)[0]
    assert open_mouth > .65
    assert close_mouth < open_mouth / 4
    driver.reset()
    assert not driver.update(silence).any()
    np.testing.assert_array_equal(driver.update(vowel), painting.WaveformMouth(16000).update(vowel))


def test_processor_drops_interrupted_audio_and_pads_only_final_frame():
    portrait = painting.PaintingPortrait(_pixels(), _landmarks())
    processor = PaintingProcessor(portrait, fps=25, sample_rate=16000, output_audio_sample_rate=24000)
    processor.add_audio(np.ones(999), np.ones(1459), "cancelled", False)
    processor.interrupt()
    processor.add_audio(np.ones(999), np.ones(1459), "late", True)
    processor.reset_interrupt()

    original = np.arange(1210, dtype=np.float32) / 2000
    pcm = (.12 * np.sin(2 * np.pi * 870 * np.arange(807) / 16000)).astype(np.float32)
    processor.add_audio(pcm[:480], original[:720], "next", False)
    processor.add_audio(pcm[480:], original[720:], "next", True)

    done = threading.Event()
    sounds, frames, ended = [], [], []

    def end(turn):
        ended.append(turn)
        done.set()

    processor.set_callbacks(FlashHeadProcessorCallbacks(frames.append, sounds.append, end))
    processor.start()
    try:
        assert done.wait(1)
    finally:
        processor.stop()
    assert ended == ["next"]
    assert len(frames) == len(sounds) >= 2
    np.testing.assert_array_equal(np.concatenate(sounds[:2]), np.pad(original, (0, 1920 - original.size)))
    assert np.any(frames[0] != portrait.pixels)
    assert processor._output_queue.empty()
