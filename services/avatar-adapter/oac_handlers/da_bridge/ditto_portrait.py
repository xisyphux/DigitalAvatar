"""Audio-driven whole-photo animation with Ditto motion and the photo's own pixels.

Ditto (Apache-2.0) predicts LivePortrait head motion from streaming HuBERT features and renders a
512 px head crop. The compositor moves the original photo along the optical flow between that render
and a neutral render, so brushwork, background and body stay pixel-exact. Only content the photo does
not contain (an open mouth, closing eyelids) comes from the render. With ``AnimalAssets``, frontal cat and
dog faces (and similar mammals) are rendered by LivePortrait's animal networks from the same motion.
"""

from __future__ import annotations

import copy
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from loguru import logger
from PIL import Image

from da_bridge.portrait_subject import MAMMAL_LABELS, FaceCandidate, SubjectDecision, decide, is_person

if TYPE_CHECKING:
    from da_bridge.flashhead_portrait_framing import WholeScene

FPS = 25
SAMPLE_RATE = 16000
SAMPLES_PER_FRAME = SAMPLE_RATE // FPS
# HuBERT streaming window in frames: history, emitted, lookahead.
CHUNK = (3, 5, 2)
HOP_FRAMES = CHUNK[1]
HOP_SAMPLES = HOP_FRAMES * SAMPLES_PER_FRAME
_WINDOW_SAMPLES = sum(CHUNK) * SAMPLES_PER_FRAME + 80
_CROP = 512
_MAX_SIDE = 1024
# The compositor remaps the head box on the CPU every frame; larger boxes are downscaled first. Measured per frame:
# 640 px 18.6 ms, 800 px 25.8 ms (P95 28.1), 1024 px 31.7 ms (P95 34.5) against a 40 ms budget at 25 FPS.
_MAX_BOX_SIDE = 800
_CFG = "ditto_cfg/v0.4_hubert_cfg_pytorch.pkl"
_EMOTION = [3, 4]  # Ditto labels: happy + neutral keeps a resting smile.

_LIP_INDICES = (61, 291)
_NOSE_TIP, _CHIN = 2, 152


@dataclass(frozen=True)
class DittoSettings:
    expression_scale: float = 0.9
    # Animal faces respond weakly to human expression deltas; LivePortrait's own animal demo multiplies by 1.75.
    animal_expression_scale: float = 1.5
    # 80-frame motion windows advance by 80 - overlap frames: 5 starts replies ~0.4 s sooner than upstream's 10.
    # Twice the diffusion calls at 6 steps instead of 10 keep the GPU load (and lip sync) where it was.
    sampling_timesteps: int = 6
    overlap_frames: int = 75


@dataclass(frozen=True)
class AnimalAssets:
    liveportrait_dir: Path
    weights_dir: Path
    xpose_weights: Path
    detector: Path


class SourceWarpCompositor:
    """Warp the original photo with the motion between a neutral render and each rendered frame."""

    def __init__(self, source_rgb: np.ndarray, crop_to_source: np.ndarray, neutral: np.ndarray,
                 mouth_box: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None, *,
                 occlusion: tuple[float, float] = (10.0, 28.0), detail_sigma: float = 2.5) -> None:
        self.source = source_rgb
        height, width = source_rgb.shape[:2]
        self._to_source = crop_to_source[:2].astype(np.float64)
        to_crop = cv2.invertAffineTransform(self._to_source)
        corners = cv2.transform(np.array([[[0, 0], [_CROP - 1, 0], [0, _CROP - 1], [_CROP - 1, _CROP - 1]]],
                                         np.float64), self._to_source)[0]
        x0, y0 = np.maximum(np.floor(corners.min(0)).astype(int), 0)
        x1, y1 = np.ceil(corners.max(0)).astype(int) + 1
        self.box = (int(x0), int(y0), int(min(width, x1)), int(min(height, y1)))
        bx0, by0, bx1, by1 = self.box
        gx, gy = np.meshgrid(np.arange(bx0, bx1, dtype=np.float32), np.arange(by0, by1, dtype=np.float32))
        self._crop_x = (to_crop[0, 0] * gx + to_crop[0, 1] * gy + to_crop[0, 2]).astype(np.float32)
        self._crop_y = (to_crop[1, 0] * gx + to_crop[1, 1] * gy + to_crop[1, 2]).astype(np.float32)
        self._grid_x, self._grid_y = np.meshgrid(np.arange(_CROP, dtype=np.float32), np.arange(_CROP, dtype=np.float32))
        self._fade = _border_fade(_CROP, 0.8)
        self._neutral = neutral.astype(np.float32)
        self._neutral_gray = cv2.cvtColor(neutral, cv2.COLOR_RGB2GRAY)
        self._occlusion = occlusion
        self._detail_sigma = detail_sigma
        self._flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        source_crop = cv2.warpAffine(source_rgb, to_crop, (_CROP, _CROP), flags=cv2.INTER_LINEAR).astype(np.float32)
        # Low-frequency colour the decoder does not reproduce; added back to rendered mouth content.
        self._colour = cv2.GaussianBlur(source_crop - self._neutral, (0, 0), 6)
        self._mouth: np.ndarray | None = None
        self._mouth_region: tuple[slice, slice] = (slice(0), slice(0))
        if mouth_box is not None:
            weight = _mouth_weight(self.box, *mouth_box)
            rows, cols = np.nonzero(weight[..., 0] > 1e-3)
            if rows.size:
                margin = int(np.ceil(3 * detail_sigma)) + 2
                self._mouth_region = (slice(max(0, rows.min() - margin), rows.max() + margin + 1),
                                      slice(max(0, cols.min() - margin), cols.max() + margin + 1))
                self._mouth = weight[self._mouth_region]

    def __call__(self, render_rgb: np.ndarray) -> np.ndarray:
        rendered = render_rgb.astype(np.float32)
        flow = self._flow.calc(cv2.cvtColor(render_rgb, cv2.COLOR_RGB2GRAY), self._neutral_gray, None)
        flow *= self._fade[..., None]
        map_x, map_y = self._grid_x + flow[..., 0], self._grid_y + flow[..., 1]
        neutral = cv2.remap(self._neutral, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        error = cv2.GaussianBlur(np.abs(neutral - rendered).mean(-1), (0, 0), 2.0)
        low, high = self._occlusion
        revealed = cv2.dilate(np.clip((error - low) / (high - low), 0, 1), np.ones((5, 5), np.uint8))
        revealed = cv2.GaussianBlur(revealed, (0, 0), 3.0) * self._fade
        colour = cv2.remap(self._colour, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

        flow_x = cv2.remap(flow[..., 0], self._crop_x, self._crop_y, cv2.INTER_LINEAR, borderValue=0)
        flow_y = cv2.remap(flow[..., 1], self._crop_x, self._crop_y, cv2.INTER_LINEAR, borderValue=0)
        a = self._to_source
        crop_x, crop_y = self._crop_x + flow_x, self._crop_y + flow_y
        source_x = (a[0, 0] * crop_x + a[0, 1] * crop_y + a[0, 2]).astype(np.float32)
        source_y = (a[1, 0] * crop_x + a[1, 1] * crop_y + a[1, 2]).astype(np.float32)
        moved = cv2.remap(self.source, source_x, source_y, cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REFLECT).astype(np.float32)
        rendered_box = cv2.remap(rendered + colour, self._crop_x, self._crop_y, cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_REPLICATE)
        revealed_box = cv2.remap(revealed, self._crop_x, self._crop_y, cv2.INTER_LINEAR, borderValue=0)[..., None]
        if self._mouth is not None:
            # Optical flow under-follows wide lip motion; take mouth shape from the render and texture from the photo.
            sigma = self._detail_sigma
            region = moved[self._mouth_region]
            detail = region - cv2.GaussianBlur(region, (0, 0), sigma)
            shape = cv2.GaussianBlur(rendered_box[self._mouth_region], (0, 0), sigma)
            region += (shape + detail - region) * self._mouth
        frame = self.source.copy()
        bx0, by0, bx1, by1 = self.box
        frame[by0:by1, bx0:bx1] = np.clip(moved + (rendered_box - moved) * revealed_box, 0, 255).astype(np.uint8)
        return frame


def _border_fade(side: int, inner: float) -> np.ndarray:
    margin = (1 - inner) / 2
    ramp = np.clip(np.minimum(np.linspace(0, 1, side), np.linspace(1, 0, side)) / margin, 0, 1).astype(np.float32)
    return np.minimum.outer(ramp, ramp)


def _mouth_weight(box: tuple[int, int, int, int], left: np.ndarray, right: np.ndarray,
                  nose: np.ndarray, chin: np.ndarray) -> np.ndarray:
    bx0, by0, bx1, by1 = box
    centre = (left + right) / 2 * 0.55 + chin * 0.45
    axes = (int(np.linalg.norm(right - left) * 0.95), int(np.linalg.norm(chin - nose) * 0.62))
    angle = float(np.degrees(np.arctan2(right[1] - left[1], right[0] - left[0])))
    weight = np.zeros((by1 - by0, bx1 - bx0), np.float32)
    cv2.ellipse(weight, (int(centre[0] - bx0), int(centre[1] - by0)), axes, angle, 0, 360, 1.0, -1)
    return cv2.GaussianBlur(weight, (0, 0), max(2.0, axes[1] * 0.25))[..., None]


def _mouth_landmarks(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    from mediapipe.python.solutions.face_mesh import FaceMesh

    with FaceMesh(static_image_mode=True, max_num_faces=1, min_detection_confidence=0.3) as mesh:
        result = mesh.process(rgb)
    if not result.multi_face_landmarks:
        return None
    height, width = rgb.shape[:2]
    points = np.array([(p.x * width, p.y * height) for p in result.multi_face_landmarks[0].landmark])
    return points[_LIP_INDICES[0]], points[_LIP_INDICES[1]], points[_NOSE_TIP], points[_CHIN]


@dataclass(frozen=True)
class DittoPortrait:
    """One uploaded photo, registered once; each session builds its own motion state."""

    runtime: DittoRuntime
    source: dict[str, Any]
    compositor: SourceWarpCompositor
    size: tuple[int, int]
    animal: bool = False

    @property
    def scene(self) -> WholeScene:
        full = {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}
        return {"crop": dict(full), "source": dict(full)}  # type: ignore[typeddict-item]

    def session(self) -> DittoSession:
        return DittoSession(self)


class DittoRuntime:
    """Ditto weights shared by every session. GPU calls from all sessions go through ``lock``."""

    def __init__(self, source_dir: str | Path, model_dir: str | Path, *, animals: AnimalAssets | None = None,
                 settings: DittoSettings | None = None, device: str = "cuda") -> None:
        source_dir, model_dir = Path(source_dir), Path(model_dir)
        if str(source_dir) not in sys.path:
            sys.path.insert(0, str(source_dir))
        import torch
        from core.atomic_components.audio2motion import Audio2Motion
        from core.atomic_components.cfg import parse_cfg
        from core.atomic_components.decode_f3d import DecodeF3D
        from core.atomic_components.motion_stitch import MotionStitch
        from core.atomic_components.source2info import Source2Info
        from core.atomic_components.warp_f3d import WarpF3D
        from core.atomic_components.wav2feat import Wav2Feat

        self.settings = settings or DittoSettings()
        self.lock = threading.Lock()
        self._torch = torch
        (registrar, condition, lmdm, stitch, warp, decoder, wav2feat,
         self.defaults) = parse_cfg(str(model_dir / _CFG), str(model_dir / "ditto_pytorch"), None)
        self.source2info = Source2Info(**registrar)
        self.condition_cfg = condition
        self.audio2motion = Audio2Motion(lmdm)
        self.stitch = MotionStitch(stitch)
        self._warp = WarpF3D(warp).warp_net.model
        self._decode = DecodeF3D(decoder).decoder.model
        self.wav2feat = Wav2Feat(**wav2feat)
        self.audio2motion.lmdm.setup(self.settings.sampling_timesteps)
        self.device = device
        self._crop = {k: self.defaults[k] for k in ("crop_scale", "crop_vx_ratio", "crop_vy_ratio", "crop_flag_do_rot")}
        self._animal_faces: Any = None
        self._animal_networks: Any = None
        self._scene_objects: Any = None
        if animals is not None:
            from da_bridge.ditto_animals import AnimalFaces, AnimalNetworks, SceneObjects

            self._animal_faces = AnimalFaces(animals.liveportrait_dir, animals.xpose_weights, device)
            self._animal_networks = AnimalNetworks(animals.weights_dir, device)
            self._scene_objects = SceneObjects(animals.detector)
        logger.info("Ditto runtime loaded from {} (timesteps={}, expression={}, animals={})", model_dir,
                    self.settings.sampling_timesteps, self.settings.expression_scale, animals is not None)

    @property
    def animals(self) -> bool:
        return self._animal_networks is not None

    def warm_animals(self) -> None:
        if not self.animals:
            return
        from core.atomic_components.motion_stitch import transform_keypoint

        blank = np.full((512, 512, 3), 127, np.uint8)
        bchw = np.full((1, 3, 256, 256), 0.5, np.float32)
        with self.lock:
            self._scene_objects(blank)
            self._animal_faces.keypoints(blank)
            info = self._animal_networks.motion(bchw)
            x_s = transform_keypoint(info)
            self.render(self._torch.from_numpy(self._animal_networks.appearance(bchw)).to(self.device), x_s, x_s,
                        animal=True)

    def render(self, f_s: Any, x_s: np.ndarray, x_d: np.ndarray, *, animal: bool = False) -> np.ndarray:
        torch = self._torch
        warp, decode = ((self._animal_networks.warp, self._animal_networks.decode) if animal
                        else (self._warp, self._decode))
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            image = decode(warp(f_s, torch.from_numpy(x_s).to(self.device), torch.from_numpy(x_d).to(self.device)))
        return (image[0].permute(1, 2, 0).clamp(0, 1) * 255).to(torch.uint8).cpu().numpy()

    def prepare(self, image: Image.Image) -> DittoPortrait | None:
        """Register a photo; ``None`` when it shows neither a person nor a usable frontal mammal face."""
        image = image.convert("RGB")
        image.thumbnail((_MAX_SIDE, _MAX_SIDE), Image.Resampling.LANCZOS)
        rgb = np.ascontiguousarray(np.asarray(image))
        if not self.animals:
            return self._prepare_person(rgb)
        with self.lock:
            decision, keypoints = self._classify(rgb)
        if decision.subject == "human":
            return self._prepare_person(rgb)
        if decision.subject == "animal" and keypoints is not None:
            return self._prepare_animal(rgb, keypoints, decision.label)
        logger.info("Ditto portrait status=no_subject input={}x{} reason={} label={}", *image.size,
                    decision.reason, decision.label)
        return None

    def _classify(self, rgb: np.ndarray) -> tuple[SubjectDecision, np.ndarray | None]:
        detections, _ = self.source2info.insightface_det(rgb)
        face = None
        if len(detections):
            x1, y1, x2, y2, score = (float(v) for v in detections[int(np.argmax(detections[:, 4]))][:5])
            face = FaceCandidate(score, (x1, y1, x2, y2), _face_mesh_confirms(rgb, (x1, y1, x2, y2)))
        objects = self._scene_objects(rgb)
        keypoints = None
        if not is_person(face, objects) and any(o.label in MAMMAL_LABELS for o in objects):
            keypoints = self._animal_faces.keypoints(rgb)
        return decide(face, objects, keypoints), keypoints

    def _prepare_person(self, rgb: np.ndarray) -> DittoPortrait | None:
        from core.atomic_components.motion_stitch import transform_keypoint

        height, width = rgb.shape[:2]
        crop = self._crop
        with self.lock:
            try:
                info = self.source2info(rgb, None, **crop)
            except (AttributeError, TypeError, IndexError, ValueError, cv2.error) as exc:
                logger.info("Ditto portrait status=no_face input={}x{} ({})", width, height, type(exc).__name__)
                return None
            if info is None:
                logger.info("Ditto portrait status=no_face input={}x{}", width, height)
                return None
            f_s = self._torch.from_numpy(info["f_s"]).to(self.device)
            x_s = transform_keypoint(info["x_s_info"])
            neutral = self.render(f_s, x_s, x_s)
        crop_to_source = np.asarray(info["M_c2o"], dtype=np.float64)
        rgb, crop_to_source, _ = _limit_head_box(rgb, crop_to_source)
        rgb = _even(rgb)
        compositor = SourceWarpCompositor(rgb, crop_to_source, neutral, _mouth_landmarks(rgb))
        source = {
            "x_s_info": info["x_s_info"], "f_s": f_s, "eye_open": info["eye_open"], "eye_ball": info["eye_ball"],
            "sc": info["x_s_info"]["kp"].flatten(),
        }
        logger.info("Ditto portrait status=ready subject=human output={}x{} head_box={}", rgb.shape[1], rgb.shape[0],
                    compositor.box)
        return DittoPortrait(self, source, compositor, (rgb.shape[1], rgb.shape[0]))

    def _prepare_animal(self, rgb: np.ndarray, keypoints: np.ndarray, label: str | None) -> DittoPortrait:
        from core.atomic_components.motion_stitch import transform_keypoint

        networks = self._animal_networks
        crop = self._animal_faces.crop(rgb, keypoints, scale=self._crop["crop_scale"],
                                       vx_ratio=self._crop["crop_vx_ratio"], vy_ratio=self._crop["crop_vy_ratio"],
                                       flag_do_rot=self._crop["crop_flag_do_rot"])
        small = cv2.resize(crop["img_crop"], (256, 256), interpolation=cv2.INTER_AREA)
        bchw = (small.astype(np.float32) / 255.0)[None].transpose(0, 3, 1, 2)
        with self.lock:
            x_s_info = networks.motion(bchw)
            f_s = self._torch.from_numpy(networks.appearance(bchw)).to(self.device)
            x_s = transform_keypoint(x_s_info)
            neutral = self.render(f_s, x_s, x_s, animal=True)
        rgb, crop_to_source, scale = _limit_head_box(rgb, np.asarray(crop["M_c2o"], dtype=np.float64))
        rgb = _even(rgb)
        points = keypoints * scale
        nose, lower_lip = points[4], points[8]
        mouth = (points[5], points[6], nose, lower_lip + (lower_lip - nose) * 0.6)
        compositor = SourceWarpCompositor(rgb, crop_to_source, neutral, mouth)
        # Ditto conditions motion on its canonical character, so the source eye state is never read.
        source = {"x_s_info": x_s_info, "f_s": f_s, "eye_open": np.zeros((1, 2), np.float32),
                  "eye_ball": np.zeros((1, 6), np.float32), "sc": x_s_info["kp"].flatten()}
        logger.info("Ditto portrait status=ready subject=animal label={} output={}x{} head_box={}", label,
                    rgb.shape[1], rgb.shape[0], compositor.box)
        return DittoPortrait(self, source, compositor, (rgb.shape[1], rgb.shape[0]), animal=True)


def _face_mesh_confirms(rgb: np.ndarray, box: tuple[float, float, float, float]) -> bool:
    from mediapipe.python.solutions.face_mesh import FaceMesh

    x1, y1, x2, y2 = box
    cx, cy, side = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1) * 1.8
    crop = rgb[int(max(0, cy - side / 2)):int(cy + side / 2), int(max(0, cx - side / 2)):int(cx + side / 2)]
    if crop.size == 0:
        return False
    with FaceMesh(static_image_mode=True, max_num_faces=1, min_detection_confidence=0.5) as mesh:
        return mesh.process(np.ascontiguousarray(crop)).multi_face_landmarks is not None


def _even(rgb: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(rgb[:rgb.shape[0] - rgb.shape[0] % 2, :rgb.shape[1] - rgb.shape[1] % 2])


def _limit_head_box(rgb: np.ndarray, crop_to_source: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    side = _CROP * float(np.hypot(crop_to_source[0, 0], crop_to_source[1, 0]))
    if side <= _MAX_BOX_SIDE:
        return rgb, crop_to_source, 1.0
    scale = _MAX_BOX_SIDE / side
    small = cv2.resize(rgb, (round(rgb.shape[1] * scale), round(rgb.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    return small, np.diag([scale, scale, 1.0]) @ crop_to_source, scale


class DittoSession:
    """Online motion state for one call: 200 ms audio hops in, motion frames out ~14 frames later."""

    def __init__(self, portrait: DittoPortrait) -> None:
        from core.atomic_components.audio2motion import Audio2Motion
        from core.atomic_components.condition_handler import ConditionHandler
        from core.atomic_components.motion_stitch import MotionStitch

        runtime = portrait.runtime
        settings = runtime.settings
        defaults = runtime.defaults
        source = portrait.source
        self.runtime = runtime
        self.portrait = portrait
        self.compositor = portrait.compositor
        self._x_s_info = source["x_s_info"]
        self._f_s = source["f_s"]

        self._condition = ConditionHandler(**runtime.condition_cfg)
        self._condition.setup({"x_s_info_lst": [self._x_s_info], "eye_open_lst": [source["eye_open"]],
                               "eye_ball_lst": [source["eye_ball"]], "sc": source["sc"]}, _EMOTION,
                              ch_info=defaults["ch_info"])
        self._motion = Audio2Motion.__new__(Audio2Motion)
        self._motion.lmdm = runtime.audio2motion.lmdm
        self._motion.setup(self._condition.x_s_info_0, overlap_v2=settings.overlap_frames,
                           fix_kp_cond=defaults["fix_kp_cond"], fix_kp_cond_dim=defaults["fix_kp_cond_dim"],
                           sampling_timesteps=settings.sampling_timesteps, online_mode=True,
                           v_min_max_for_clip=defaults["v_min_max_for_clip"], smo_k_d=defaults["smo_k_d"])
        self._stitch = MotionStitch.__new__(MotionStitch)
        self._stitch.stitch_net = runtime.stitch.stitch_net
        self._animal = portrait.animal
        scale = settings.animal_expression_scale if portrait.animal else settings.expression_scale
        # LivePortrait never trained its stitching network on animals.
        self._stitch.setup(N_d=-1, use_d_keys={"exp": scale, "pitch": 1, "yaw": 1, "roll": 1, "t": 1},
                           relative_d=True, drive_eye=True, delta_eye_arr=defaults["delta_eye_arr"],
                           delta_eye_open_n=0, fade_out_keys=defaults["fade_out_keys"], fade_type="",
                           flag_stitching=not portrait.animal, is_image_flag=True, x_s_info=self._x_s_info, d0=None,
                           ch_info=defaults["ch_info"], overall_ctrl_info={})
        self._stitch.set_Nd(-1)

        self._window = self._motion.seq_frames
        self._valid = self._motion.valid_clip_len
        self._fuse = self._motion.fuse_length
        self._audio = np.zeros(CHUNK[0] * SAMPLES_PER_FRAME, dtype=np.float32)
        with runtime.lock:
            self._features = runtime.wav2feat.wav2feat(
                np.zeros(settings.overlap_frames * SAMPLES_PER_FRAME, dtype=np.float32), sr=SAMPLE_RATE)
        self._condition_offset = -len(self._features)
        self._pending = self._features[:0]
        self._result: np.ndarray | None = None
        self._result_start: int | None = None
        self._local = 0
        self._global = 0

    def push(self, samples: np.ndarray) -> list[dict[str, np.ndarray]]:
        """Feed 16 kHz mono audio and return the motion of every frame that became available."""
        self._audio = np.concatenate((self._audio, np.asarray(samples, dtype=np.float32).reshape(-1)))
        motions: list[dict[str, np.ndarray]] = []
        while len(self._audio) >= _WINDOW_SAMPLES:
            with self.runtime.lock:
                features = self.runtime.wav2feat(self._audio[:_WINDOW_SAMPLES], chunksize=CHUNK)
            self._audio = self._audio[HOP_SAMPLES:]
            self._pending = np.concatenate((self._pending, features), 0)
            if len(self._pending) >= self._valid:
                motions += self._predict()
        return motions

    def _predict(self) -> list[dict[str, np.ndarray]]:
        self._features = np.concatenate((self._features, self._pending), 0)
        self._pending = self._pending[:0]
        motions: list[dict[str, np.ndarray]] = []
        while len(self._features) - self._local >= self._window:
            features = self._features[self._local:self._local + self._window]
            condition = self._condition(features, self._global + self._condition_offset)
            with self.runtime.lock:
                self._result = self._motion(condition, self._result)
            if self._result_start is None:
                self._result_start = self._result.shape[1] - self._fuse
                self._stitch.d0 = self._motion.cvt_fmt(self._result[0:1])[0]
            else:
                valid = self._result[:, self._result_start:self._result_start + self._valid]
                motions += self._motion.cvt_fmt(valid)
                self._result_start += self._valid
            self._local += self._valid
            self._global += self._valid
            excess = self._result.shape[1] - self._window * 2
            if excess > 0:
                self._result = self._result[:, excess:]
                self._result_start -= excess
        excess = len(self._features) - self._window * 2
        if excess > 0:
            self._features = self._features[excess:]
            self._local -= excess
        return motions

    def render(self, motion: dict[str, np.ndarray], mouth: float = 1.0) -> np.ndarray:
        """RGB 512 px head render; ``mouth`` below 1 eases the expression back to the photo's own."""
        controls = {"vad_alpha": mouth} if mouth < 1 else {}
        x_s, x_d = self._stitch(self._x_s_info, copy.deepcopy(motion), **controls)
        with self.runtime.lock:
            return self.runtime.render(self._f_s, x_s, x_d, animal=self._animal)
