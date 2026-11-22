"""Decide whether a whole photo shows a person, a frontal mammal face, or neither.

A detected face alone is not enough: InsightFace also fires on some dogs and monkeys. A person needs a confirmed
face mesh and must not sit inside an animal box without a person box around it. Mammal class names from COCO are
unreliable for close-ups (a Shiba Inu reads as "bear", an alpaca as "dog"), so any mammal box qualifies and the
animal face keypoints decide whether the face is frontal and large enough for the animal renderer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

Box = tuple[float, float, float, float]  # left, top, right, bottom in pixels
Subject = Literal["human", "animal"]

MAMMAL_LABELS = frozenset({"cat", "dog", "bear", "sheep", "cow", "horse", "elephant", "zebra", "giraffe",
                           "teddy bear"})
_FACE_SCORE = 0.6
_PERSON_SCORE = 0.3
_ANIMAL_SCORE = 0.4
_MIN_EYE_SPAN = 48.0
_MAX_NOSE_OFFSET = 0.3
_MAX_NOSE_DROP = 1.1
_MOUTH_SPAN = (0.3, 1.6)


@dataclass(frozen=True)
class FaceCandidate:
    score: float
    box: Box
    mesh: bool


@dataclass(frozen=True)
class DetectedObject:
    label: str
    score: float
    box: Box


@dataclass(frozen=True)
class SubjectDecision:
    subject: Subject | None
    reason: str
    label: str | None = None


def _contains(box: Box, point: tuple[float, float]) -> bool:
    x, y = point
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def is_person(face: FaceCandidate | None, objects: list[DetectedObject]) -> bool:
    if face is None or face.score < _FACE_SCORE or not face.mesh:
        return False
    centre = ((face.box[0] + face.box[2]) / 2, (face.box[1] + face.box[3]) / 2)
    in_person = any(o.label == "person" and o.score >= _PERSON_SCORE and _contains(o.box, centre) for o in objects)
    in_animal = any(o.label in MAMMAL_LABELS and o.score >= _ANIMAL_SCORE and _contains(o.box, centre)
                    for o in objects)
    return in_person or not in_animal


def frontal_animal_face(keypoints: np.ndarray) -> str | None:
    """None when the 9 X-Pose animal-face keypoints describe a usable frontal face, otherwise the reason."""
    right_eye, left_eye, nose = keypoints[0:2].mean(0), keypoints[2:4].mean(0), keypoints[4]
    axis = left_eye - right_eye
    span = float(np.linalg.norm(axis))
    if span < _MIN_EYE_SPAN:
        return "animal_face_too_small"
    unit = axis / span
    to_nose = nose - (right_eye + left_eye) / 2
    if abs(float(to_nose @ unit)) / span > _MAX_NOSE_OFFSET:
        return "animal_face_not_frontal"
    if abs(float(to_nose[0] * unit[1] - to_nose[1] * unit[0])) / span > _MAX_NOSE_DROP:
        return "animal_face_not_frontal"
    mouth = float(np.linalg.norm(keypoints[5] - keypoints[6])) / span
    if not _MOUTH_SPAN[0] <= mouth <= _MOUTH_SPAN[1]:
        return "animal_mouth_not_found"
    return None


def decide(face: FaceCandidate | None, objects: list[DetectedObject],
           animal_keypoints: np.ndarray | None) -> SubjectDecision:
    if is_person(face, objects):
        return SubjectDecision("human", "person_face")
    animals = sorted((o for o in objects if o.label in MAMMAL_LABELS and o.score >= _ANIMAL_SCORE),
                     key=lambda o: o.score, reverse=True)
    if not animals:
        return SubjectDecision(None, "no_person_or_mammal")
    best = animals[0]
    if animal_keypoints is None:
        return SubjectDecision(None, "animal_face_unavailable", best.label)
    if not _contains(best.box, (float(animal_keypoints[4][0]), float(animal_keypoints[4][1]))):
        return SubjectDecision(None, "animal_face_outside_animal", best.label)
    rejected = frontal_animal_face(animal_keypoints)
    if rejected is not None:
        return SubjectDecision(None, rejected, best.label)
    return SubjectDecision("animal", "frontal_mammal_face", best.label)
