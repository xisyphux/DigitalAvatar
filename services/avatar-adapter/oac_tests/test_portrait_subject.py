import numpy as np
import pytest
from da_bridge.portrait_subject import DetectedObject, FaceCandidate, decide, frontal_animal_face, is_person

_FACE = FaceCandidate(0.84, (100, 80, 180, 170), mesh=True)
_PERSON = DetectedObject("person", 0.9, (40, 20, 300, 480))


def _animal_face(scale: float = 1.0, nose_x: float = 150.0) -> np.ndarray:
    points = [(100, 100), (130, 100), (170, 100), (200, 100), (nose_x, 150), (125, 175), (175, 175),
              (150, 168), (150, 185)]
    return np.array(points, dtype=np.float32) * scale


@pytest.mark.parametrize(("face", "objects", "expected"), [
    (_FACE, [_PERSON], True),
    # Paintings where COCO misses the person still count, as long as no animal box claims the face.
    (_FACE, [], True),
    (_FACE, [DetectedObject("dog", 0.65, (300, 0, 600, 400)), _PERSON], True),
    # InsightFace fires on some dogs and monkeys: the face sits in an animal box with no person around it.
    (FaceCandidate(0.69, (100, 80, 180, 170), mesh=True), [DetectedObject("dog", 0.83, (0, 0, 400, 400))], False),
    (FaceCandidate(0.52, (100, 80, 180, 170), mesh=True), [], False),
    (FaceCandidate(0.9, (100, 80, 180, 170), mesh=False), [_PERSON], False),
    (None, [_PERSON], False),
])
def test_person_needs_a_confirmed_face_outside_unclaimed_animal_boxes(face, objects, expected):
    assert is_person(face, objects) is expected


def test_frontal_mammal_face_routes_to_animals_whatever_coco_calls_it():
    for label in ("dog", "bear", "sheep", "teddy bear"):
        decision = decide(None, [DetectedObject(label, 0.7, (0, 0, 400, 400))], _animal_face())
        assert (decision.subject, decision.label) == ("animal", label)


@pytest.mark.parametrize(("objects", "keypoints", "reason"), [
    ([DetectedObject("bird", 0.92, (0, 0, 400, 400))], _animal_face(), "no_person_or_mammal"),
    ([DetectedObject("person", 0.2, (0, 0, 400, 400))], None, "no_person_or_mammal"),
    ([DetectedObject("dog", 0.3, (0, 0, 400, 400))], _animal_face(), "no_person_or_mammal"),
    ([DetectedObject("horse", 0.87, (0, 0, 400, 400))], _animal_face(nose_x=215), "animal_face_not_frontal"),
    ([DetectedObject("cat", 0.75, (0, 0, 400, 400))], _animal_face(scale=0.5), "animal_face_too_small"),
    ([DetectedObject("dog", 0.8, (300, 300, 600, 600))], _animal_face(), "animal_face_outside_animal"),
    ([DetectedObject("dog", 0.8, (0, 0, 400, 400))], None, "animal_face_unavailable"),
])
def test_other_photos_fall_back_with_a_reason(objects, keypoints, reason):
    decision = decide(None, objects, keypoints)
    assert decision.subject is None and decision.reason == reason


def test_person_wins_over_a_pet_in_the_same_photo():
    objects = [_PERSON, DetectedObject("dog", 0.65, (300, 0, 600, 400))]
    assert decide(_FACE, objects, _animal_face()).subject == "human"


def test_profile_face_with_dropped_nose_is_rejected():
    points = _animal_face()
    points[4] = (150, 100 + 1.3 * 70)
    assert frontal_animal_face(points) == "animal_face_not_frontal"
    points = _animal_face()
    points[5], points[6] = (148, 175), (152, 175)
    assert frontal_animal_face(points) == "animal_mouth_not_found"
