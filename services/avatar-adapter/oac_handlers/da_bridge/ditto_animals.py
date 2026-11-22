"""LivePortrait animal networks, X-Pose animal-face keypoints and the COCO detector behind subject routing.

LivePortrait's animal models share keys and shapes with the human networks Ditto ships, so Ditto's audio
motion drives them directly. X-Pose and LivePortrait's crop helper import a top-level ``src`` package, which
collides with OpenAvatarChat's own ``src``; they are imported once with the LivePortrait checkout in front and
OpenAvatarChat's modules restored afterwards.
"""

from __future__ import annotations

import pickle
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from da_bridge.portrait_subject import DetectedObject

_XPOSE_CONFIG = "src/utils/dependencies/XPose/config_model/UniPose_SwinT.py"
_EMBEDDINGS = "src/utils/resources/clip_embedding_9.pkl"
_NETWORKS = ("appearance_feature_extractor", "motion_extractor", "warping_module", "spade_generator")


def _deformable_attention(value: Any, shapes: Any, _level_start: Any, sampling_locations: Any,
                          attention_weights: Any, _im2col_step: int) -> Any:
    """PyTorch form of X-Pose's MultiScaleDeformableAttention op; registration only, so no CUDA build is needed."""
    import torch
    import torch.nn.functional as F

    n, _, heads, dim = value.shape
    _, queries, _, levels, points, _ = sampling_locations.shape
    values = value.split([int(h) * int(w) for h, w in shapes], dim=1)
    grids = 2 * sampling_locations - 1
    sampled = []
    for level, (h, w) in enumerate(shapes):
        v = values[level].flatten(2).transpose(1, 2).reshape(n * heads, dim, int(h), int(w))
        g = grids[:, :, :, level].transpose(1, 2).flatten(0, 1)
        sampled.append(F.grid_sample(v.float(), g.float(), mode="bilinear", padding_mode="zeros", align_corners=False))
    weights = attention_weights.transpose(1, 2).reshape(n * heads, 1, queries, levels * points).float()
    out = (torch.stack(sampled, dim=-2).flatten(-2) * weights).sum(-1).view(n, heads * dim, queries)
    return out.transpose(1, 2).contiguous().to(value.dtype)


@contextmanager
def _liveportrait_imports(root: Path) -> Iterator[None]:
    import cv2

    saved = {name: module for name, module in sys.modules.items() if name == "src" or name.startswith("src.")}
    for name in saved:
        del sys.modules[name]
    sys.modules.setdefault("MultiScaleDeformableAttention",
                           types.SimpleNamespace(ms_deform_attn_forward=_deformable_attention))  # type: ignore[arg-type]
    sys.path.insert(0, str(root))
    # LivePortrait's crop module switches OpenCV to a single thread for the whole process on import.
    threads = cv2.getNumThreads()
    try:
        yield
    finally:
        cv2.setNumThreads(threads)
        sys.path.remove(str(root))
        for name in [n for n in sys.modules if n == "src" or n.startswith("src.")]:
            del sys.modules[name]
        sys.modules.update(saved)


class AnimalFaces:
    """X-Pose 9-point animal-face keypoints and LivePortrait's crop for them."""

    def __init__(self, liveportrait_dir: str | Path, xpose_weights: str | Path, device: str = "cuda") -> None:
        import torch

        root = Path(liveportrait_dir)
        with _liveportrait_imports(root):
            from src.utils.crop import crop_image
            from src.utils.dependencies.XPose import transforms
            from src.utils.dependencies.XPose.models import build_model
            from src.utils.dependencies.XPose.predefined_keypoints import animal_face
            from src.utils.dependencies.XPose.util.config import Config
            from src.utils.helper import clean_state_dict

            config = Config.fromfile(str(root / _XPOSE_CONFIG))
            config.device = device
            model = build_model(config)
        checkpoint = torch.load(str(xpose_weights), map_location="cpu", weights_only=False)
        model.load_state_dict(clean_state_dict(checkpoint["model"]), strict=False)
        self._model = model.eval().to(device)
        self._crop = crop_image
        self._keypoint_names = animal_face["keypoints"]
        self._transform = transforms.Compose([
            transforms.RandomResize([800], max_size=1333), transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])
        with open(root / _EMBEDDINGS, "rb") as file:
            instance, keypoint = pickle.load(file)
        pad = 100 - keypoint.shape[0]
        self._target = {
            "instance_text_prompt": ["face"], "keypoint_text_prompt": self._keypoint_names,
            "object_embeddings_text": instance.float().to(device),
            "kpts_embeddings_text": torch.cat((keypoint.float().to(device), torch.zeros(pad, 512, device=device))),
            "kpt_vis_text": torch.cat((torch.ones(keypoint.shape[0], device=device), torch.zeros(pad, device=device))),
        }
        self._torch = torch
        self._device = device

    def keypoints(self, rgb: np.ndarray) -> np.ndarray:
        """The most confident animal face: right eye (2), left eye (2), nose tip, lip corners, upper and lower lip."""
        torch = self._torch
        image, _ = self._transform(Image.fromarray(rgb), None)
        with torch.no_grad(), torch.autocast("cuda", dtype=torch.float16):
            out = self._model(image[None].to(self._device), [self._target])
        best = int(out["pred_logits"].sigmoid()[0].max(-1)[0].argmax())
        height, width = rgb.shape[:2]
        points = out["pred_keypoints"][0][best, :2 * len(self._keypoint_names)].float().cpu().numpy()
        return points.reshape(-1, 2) * np.array([width, height], dtype=np.float32)

    def crop(self, rgb: np.ndarray, keypoints: np.ndarray, **crop: Any) -> dict[str, Any]:
        return self._crop(rgb, keypoints, dsize=512, **crop)


class AnimalNetworks:
    """LivePortrait v1.1 animal weights loaded into Ditto's own network classes."""

    def __init__(self, weights_dir: str | Path, device: str = "cuda") -> None:
        from core.models.appearance_extractor import AppearanceExtractor
        from core.models.decoder import Decoder
        from core.models.motion_extractor import MotionExtractor
        from core.models.warp_network import WarpNetwork

        root = Path(weights_dir)
        self.appearance = AppearanceExtractor(str(root / f"{_NETWORKS[0]}.pth"), device=device)
        self.motion = MotionExtractor(str(root / f"{_NETWORKS[1]}.pth"), device=device)
        self.warp = WarpNetwork(str(root / f"{_NETWORKS[2]}.pth"), device=device).model
        self.decode = Decoder(str(root / f"{_NETWORKS[3]}.pth"), device=device).model


class SceneObjects:
    """MediaPipe EfficientDet (COCO) boxes, used to tell people from animals."""

    def __init__(self, model_path: str | Path) -> None:
        from mediapipe.tasks.python import BaseOptions, vision

        self._detector = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
            base_options=BaseOptions(model_asset_path=str(model_path)), score_threshold=0.3, max_results=8))

    def __call__(self, rgb: np.ndarray) -> list[DetectedObject]:
        import mediapipe as mp

        result = self._detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)))
        objects = []
        for detection in result.detections:
            b, category = detection.bounding_box, detection.categories[0]
            objects.append(DetectedObject(category.category_name, float(category.score),
                                          (b.origin_x, b.origin_y, b.origin_x + b.width, b.origin_y + b.height)))
        return objects
