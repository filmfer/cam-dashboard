"""Hybrid Traffic & People Directional Line-Crossing Analytics Engine.

Core tracking, geometry, and motion-blob fallback run on Python 3 standard library.
Optional neural-network inference auto-activates when packages and models exist:
  1. YOLO ONNX (`onnxruntime` + `numpy` + `Pillow` + `models/*.onnx`)
  2. Ultralytics YOLO (`ultralytics` + `Pillow` + `models/*.pt|*.onnx`)
  3. Zero-dependency FFmpeg Motion-Blob Fallback (160x90 grayscale differencing)
"""

from __future__ import annotations

import collections
import copy
import io
import json
import math
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from analytics_storage import (
    ALL_CLASSES,
    ALL_CLASSES_SET,
    PEOPLE_CLASSES,
    AnalyticsStorage,
)

# Optional local AI imports (strictly guarded so stdlib mode works with zero pip installs)
try:
    import onnxruntime as _ort  # type: ignore[import-not-found]
except ImportError:
    _ort = None

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None

try:
    from PIL import Image as _PILImage  # type: ignore[import-not-found]
except ImportError:
    _PILImage = None

try:
    from ultralytics import YOLO as _UltralyticsYOLO  # type: ignore[import-not-found]
except ImportError:
    _UltralyticsYOLO = None

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_MODELS_DIR = BASE_DIR / "models"

DEFAULT_LINE: dict[str, float] = {
    "x1": 0.15,
    "y1": 0.55,
    "x2": 0.85,
    "y2": 0.55,
}

DEFAULT_ANALYTICS_CONFIG: dict[str, Any] = {
    "line": dict(DEFAULT_LINE),
    "invert_direction": False,
    "count_people": True,
    "count_vehicles": True,
    "confidence": 0.35,
    "estimate_subtypes": True,
}

# Standard COCO 80-class indices relevant to traffic & people analytics
COCO_TRAFFIC_CLASS_MAP: dict[int, str] = {
    0: "person",
    1: "bicycle",
    2: "car",
    3: "motorbike",
    5: "bus",
    7: "truck",
}

_DIRECT_LABEL_MAP: dict[str, str] = {
    "person": "person",
    "pedestrian": "person",
    "human": "person",
    "people": "person",
    "walker": "person",
    "car": "car",
    "sedan": "car",
    "hatchback": "car",
    "coupe": "car",
    "auto": "car",
    "automobile": "car",
    "vehicle": "car",
    "suv": "suv",
    "crossover": "suv",
    "jeep": "suv",
    "mpv": "suv",
    "minivan": "suv",
    "wagon": "suv",
    "pickup": "pickup",
    "pickup_truck": "pickup",
    "ute": "pickup",
    "truck": "truck",
    "lorry": "truck",
    "semi": "truck",
    "heavy_truck": "truck",
    "delivery_truck": "truck",
    "bus": "bus",
    "coach": "bus",
    "minibus": "bus",
    "shuttle": "bus",
    "motorbike": "motorbike",
    "motorcycle": "motorbike",
    "scooter": "motorbike",
    "moped": "motorbike",
    "bicycle": "bicycle",
    "bike": "bicycle",
    "cyclist": "bicycle",
}


# ---------------------------------------------------------------------------
# Configuration validation & vehicle subtype refinement
# ---------------------------------------------------------------------------

def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def normalize_line(raw_line: Any) -> dict[str, float]:
    """Validate and clamp a virtual counting line `{x1, y1, x2, y2}` to `0.0..1.0`."""
    if not isinstance(raw_line, dict):
        raise ValueError("line must be an object with x1, y1, x2, y2.")
    try:
        x1 = _clamp01(float(raw_line["x1"]))
        y1 = _clamp01(float(raw_line["y1"]))
        x2 = _clamp01(float(raw_line["x2"]))
        y2 = _clamp01(float(raw_line["y2"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("line must include numeric x1, y1, x2, y2 coordinates.") from exc

    if math.hypot(x2 - x1, y2 - y1) < 0.01:
        raise ValueError("Counting line endpoints must be distinct (length >= 0.01).")

    return {
        "x1": round(x1, 4),
        "y1": round(y1, 4),
        "x2": round(x2, 4),
        "y2": round(y2, 4),
    }


def normalize_analytics_config(
    raw: dict[str, Any] | None = None,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge and validate camera analytics configuration."""
    cfg = copy.deepcopy(DEFAULT_ANALYTICS_CONFIG)
    if isinstance(base, dict):
        if "line" in base:
            try:
                cfg["line"] = normalize_line(base["line"])
            except ValueError:
                pass
        for bkey in ("invert_direction", "count_people", "count_vehicles", "estimate_subtypes"):
            if bkey in base:
                cfg[bkey] = bool(base[bkey])
        if "confidence" in base:
            try:
                cfg["confidence"] = round(max(0.05, min(0.95, float(base["confidence"]))), 3)
            except (TypeError, ValueError):
                pass

    if isinstance(raw, dict):
        if "line" in raw and raw["line"] is not None:
            cfg["line"] = normalize_line(raw["line"])
        for bkey in ("invert_direction", "count_people", "count_vehicles", "estimate_subtypes"):
            if bkey in raw and raw[bkey] is not None:
                cfg[bkey] = bool(raw[bkey])
        if "confidence" in raw and raw["confidence"] is not None:
            try:
                cfg["confidence"] = round(max(0.05, min(0.95, float(raw["confidence"]))), 3)
            except (TypeError, ValueError) as exc:
                raise ValueError("confidence must be a number between 0.05 and 0.95.") from exc

    return cfg


def refine_vehicle_class(
    label: str,
    bbox: tuple[float, float, float, float] | list[float],
    *,
    estimate_subtypes: bool = True,
) -> str:
    """Normalize raw model labels to the 8 canonical traffic/people classes.

    Preserves native specialized labels (`suv`, `pickup`, `truck`, `bus`, etc.)
    directly. When a standard COCO detector outputs `car` and `estimate_subtypes`
    is True, applies a transparent aspect-ratio/area heuristic to distinguish
    `suv` (tall boxy medium-large) and `pickup` (elongated tall-bed) from `car`.
    Returns empty string `""` for unrelated/non-traffic labels.
    """
    raw_key = str(label or "").strip().lower().replace("-", "_").replace(" ", "_")
    canonical = _DIRECT_LABEL_MAP.get(raw_key, "")
    if not canonical:
        return ""

    # Preserve native labels directly (including specialized vehicle-type models).
    if canonical != "car" or not estimate_subtypes:
        return canonical

    try:
        x1, y1, x2, y2 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError, IndexError):
        return "car"

    w = abs(x2 - x1)
    h = abs(y2 - y1)
    if w <= 1e-6 or h <= 1e-6:
        return "car"

    aspect = w / h
    is_normalized = max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.5
    area = w * h

    if is_normalized:
        # Tall/boxy medium-large vehicle -> SUV
        if 0.75 <= aspect <= 1.48 and area >= 0.015:
            return "suv"
        # Elongated tall-bed profile -> Pickup
        if aspect >= 2.05 and area >= 0.018 and h >= 0.07:
            return "pickup"
    else:
        # Pixel-space fallback heuristic
        if 0.75 <= aspect <= 1.48 and h >= 60.0 and area >= 3600.0:
            return "suv"
        if aspect >= 2.05 and w >= 140.0 and h >= 55.0:
            return "pickup"

    return "car"


# ---------------------------------------------------------------------------
# LineCrossingTracker: IoU + centroid tracking & exact segment crossing
# ---------------------------------------------------------------------------

def _bbox_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    denom = area_a + area_b - inter
    return inter / denom if denom > 1e-9 else 0.0


def _signed_cross(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    """Signed cross product `(x2 - x1)*(py - y1) - (y2 - y1)*(px - x1)`."""
    return (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)


def _side_sign(cross_val: float, eps: float = 1e-6) -> int:
    if cross_val > eps:
        return 1
    if cross_val < -eps:
        return -1
    return 0


def _crossing_intersects_segment(
    p1x: float,
    p1y: float,
    p2x: float,
    p2y: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    eps: float = 1e-6,
) -> bool:
    """Return True if segment P1->P2 crosses finite segment (x1,y1)->(x2,y2)."""
    d1 = _signed_cross(p1x, p1y, x1, y1, x2, y2)
    d2 = _signed_cross(p2x, p2y, x1, y1, x2, y2)
    if d1 == 0.0 and d2 == 0.0:
        return False
    if (d1 > eps and d2 > eps) or (d1 < -eps and d2 < -eps):
        return False

    denom = d2 - d1
    if abs(denom) <= 1e-12:
        return False
    u = -d1 / denom
    if u < -eps or u > 1.0 + eps:
        return False

    ix = p1x + u * (p2x - p1x)
    iy = p1y + u * (p2y - p1y)

    lx = x2 - x1
    ly = y2 - y1
    seg_len_sq = lx * lx + ly * ly
    if seg_len_sq <= 1e-12:
        return False

    t = ((ix - x1) * lx + (iy - y1) * ly) / seg_len_sq
    return -eps <= t <= 1.0 + eps


@dataclass
class _Track:
    track_id: int
    obj_class: str
    confidence: float
    bbox: tuple[float, float, float, float]
    cx: float
    cy: float
    last_nonzero_pos: tuple[float, float]
    last_side: int
    missed: int = 0
    crossed: bool = False
    crossed_direction: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.track_id,
            "obj_class": self.obj_class,
            "confidence": round(self.confidence, 3),
            "bbox": [round(v, 4) for v in self.bbox],
            "cx": round(self.cx, 4),
            "cy": round(self.cy, 4),
            "crossed": self.crossed,
        }


class LineCrossingTracker:
    """Multi-object IoU + centroid tracker with exact single-count virtual line crossing."""

    def __init__(
        self,
        line: dict[str, float] | None = None,
        invert_direction: bool = False,
        count_people: bool = True,
        count_vehicles: bool = True,
        max_missed: int = 12,
        iou_threshold: float = 0.2,
        max_centroid_dist: float = 0.28,
        estimate_subtypes: bool = True,
    ) -> None:
        self.line: dict[str, float] = normalize_line(line) if line is not None else dict(DEFAULT_LINE)
        self.invert_direction: bool = bool(invert_direction)
        self.count_people: bool = bool(count_people)
        self.count_vehicles: bool = bool(count_vehicles)
        self.max_missed: int = max(1, int(max_missed))
        self.iou_threshold: float = max(0.0, min(1.0, float(iou_threshold)))
        self.max_centroid_dist: float = max(0.02, min(1.0, float(max_centroid_dist)))
        self.estimate_subtypes: bool = bool(estimate_subtypes)

        self._next_id: int = 1
        self._tracks: dict[int, _Track] = {}

    def reset(self) -> None:
        """Clear all active tracks and reset track numbering."""
        self._tracks.clear()
        self._next_id = 1

    def update_config(
        self,
        *,
        line: dict[str, float] | None = None,
        invert_direction: bool | None = None,
        count_people: bool | None = None,
        count_vehicles: bool | None = None,
        estimate_subtypes: bool | None = None,
    ) -> None:
        """Update line or filtering options live without crashing active tracks."""
        line_changed = False
        if line is not None:
            self.line = normalize_line(line)
            line_changed = True
        if invert_direction is not None:
            self.invert_direction = bool(invert_direction)
        if count_people is not None:
            self.count_people = bool(count_people)
        if count_vehicles is not None:
            self.count_vehicles = bool(count_vehicles)
        if estimate_subtypes is not None:
            self.estimate_subtypes = bool(estimate_subtypes)

        if line_changed:
            x1, y1 = self.line["x1"], self.line["y1"]
            x2, y2 = self.line["x2"], self.line["y2"]
            for tr in self._tracks.values():
                tr.last_side = _side_sign(_signed_cross(tr.cx, tr.cy, x1, y1, x2, y2))
                tr.last_nonzero_pos = (tr.cx, tr.cy)

    def _category_allowed(self, obj_class: str) -> bool:
        if obj_class in PEOPLE_CLASSES:
            return self.count_people
        return self.count_vehicles

    def get_active_tracks(self) -> list[dict[str, Any]]:
        """Return currently active tracks formatted for API/UI rendering."""
        return [
            tr.to_public_dict()
            for tr in self._tracks.values()
            if tr.missed == 0
        ]

    @property
    def active_tracks(self) -> list[dict[str, Any]]:
        return self.get_active_tracks()

    def update(
        self,
        detections: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Match detections to active tracks and return `(crossing_events, active_tracks)`."""
        parsed_dets: list[tuple[str, float, tuple[float, float, float, float], float, float]] = []
        for det in detections or ():
            if not isinstance(det, dict):
                continue
            raw_bbox = det.get("bbox")
            if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
                continue
            try:
                bx1 = _clamp01(float(raw_bbox[0]))
                by1 = _clamp01(float(raw_bbox[1]))
                bx2 = _clamp01(float(raw_bbox[2]))
                by2 = _clamp01(float(raw_bbox[3]))
            except (TypeError, ValueError):
                continue
            if bx2 < bx1:
                bx1, bx2 = bx2, bx1
            if by2 < by1:
                by1, by2 = by2, by1
            if (bx2 - bx1) <= 1e-5 or (by2 - by1) <= 1e-5:
                continue

            raw_label = det.get("obj_class") if det.get("obj_class") is not None else det.get("label", "")
            cls_name = refine_vehicle_class(
                str(raw_label),
                (bx1, by1, bx2, by2),
                estimate_subtypes=self.estimate_subtypes,
            )
            if not cls_name or cls_name not in ALL_CLASSES_SET:
                continue
            if not self._category_allowed(cls_name):
                continue

            conf = max(0.0, min(1.0, float(det.get("confidence", 1.0))))
            cx = (bx1 + bx2) * 0.5
            cy = (by1 + by2) * 0.5
            parsed_dets.append((cls_name, conf, (bx1, by1, bx2, by2), cx, cy))

        lx1, ly1 = self.line["x1"], self.line["y1"]
        lx2, ly2 = self.line["x2"], self.line["y2"]

        # Greedy bipartite matching using IoU + normalized centroid proximity
        track_ids = list(self._tracks.keys())
        candidates: list[tuple[float, int, int]] = []
        for tid in track_ids:
            tr = self._tracks[tid]
            tr_is_person = tr.obj_class in PEOPLE_CLASSES
            for d_idx, (d_cls, _d_conf, d_bbox, d_cx, d_cy) in enumerate(parsed_dets):
                same_group = (d_cls in PEOPLE_CLASSES) == tr_is_person
                if not same_group:
                    continue
                iou = _bbox_iou(tr.bbox, d_bbox)
                dist = math.hypot(d_cx - tr.cx, d_cy - tr.cy)
                if iou < self.iou_threshold and dist > self.max_centroid_dist:
                    continue
                score = (iou * 2.0) + max(0.0, 1.0 - (dist / self.max_centroid_dist))
                if d_cls == tr.obj_class:
                    score += 0.15
                candidates.append((score, tid, d_idx))

        candidates.sort(key=lambda item: item[0], reverse=True)

        matched_tracks: set[int] = set()
        matched_dets: set[int] = set()
        events: list[dict[str, Any]] = []

        for _score, tid, d_idx in candidates:
            if tid in matched_tracks or d_idx in matched_dets:
                continue
            matched_tracks.add(tid)
            matched_dets.add(d_idx)

            tr = self._tracks[tid]
            d_cls, d_conf, d_bbox, d_cx, d_cy = parsed_dets[d_idx]
            curr_side = _side_sign(_signed_cross(d_cx, d_cy, lx1, ly1, lx2, ly2))

            if (
                not tr.crossed
                and tr.last_side != 0
                and curr_side != 0
                and curr_side != tr.last_side
                and _crossing_intersects_segment(
                    tr.last_nonzero_pos[0],
                    tr.last_nonzero_pos[1],
                    d_cx,
                    d_cy,
                    lx1,
                    ly1,
                    lx2,
                    ly2,
                )
            ):
                # Side -1 -> +1 is "in", +1 -> -1 is "out" (flipped when invert_direction=True)
                raw_dir = "in" if (tr.last_side < 0 and curr_side > 0) else "out"
                direction = ("out" if raw_dir == "in" else "in") if self.invert_direction else raw_dir
                tr.crossed = True
                tr.crossed_direction = direction
                events.append(
                    {
                        "track_id": tr.track_id,
                        "direction": direction,
                        "obj_class": d_cls,
                        "confidence": round(d_conf, 3),
                        "bbox": [round(v, 4) for v in d_bbox],
                    }
                )

            tr.obj_class = d_cls
            tr.confidence = d_conf
            tr.bbox = d_bbox
            tr.cx = d_cx
            tr.cy = d_cy
            tr.missed = 0
            if curr_side != 0:
                tr.last_side = curr_side
                tr.last_nonzero_pos = (d_cx, d_cy)

        # Age and retire unmatched tracks
        for tid in track_ids:
            if tid not in matched_tracks:
                tr = self._tracks[tid]
                tr.missed += 1
                if tr.missed > self.max_missed:
                    del self._tracks[tid]

        # Spawn new tracks for unmatched detections
        for d_idx, (d_cls, d_conf, d_bbox, d_cx, d_cy) in enumerate(parsed_dets):
            if d_idx in matched_dets:
                continue
            tid = self._next_id
            self._next_id += 1
            side = _side_sign(_signed_cross(d_cx, d_cy, lx1, ly1, lx2, ly2))
            self._tracks[tid] = _Track(
                track_id=tid,
                obj_class=d_cls,
                confidence=d_conf,
                bbox=d_bbox,
                cx=d_cx,
                cy=d_cy,
                last_nonzero_pos=(d_cx, d_cy),
                last_side=side,
                missed=0,
                crossed=False,
            )

        return events, self.get_active_tracks()


# ---------------------------------------------------------------------------
# Pluggable Object Detectors (ONNX YOLO -> Ultralytics -> FFmpeg Motion Fallback)
# ---------------------------------------------------------------------------

def _discover_model_files(models_dir: Path) -> tuple[list[Path], list[Path]]:
    """Return `(onnx_files, pt_files)` inside `models_dir` ordered by preference."""
    if not models_dir.is_dir():
        return [], []
    preferred = ("vehicle_types.onnx", "yolov8n.onnx", "yolo11n.onnx", "yolov8s.onnx")
    onnx_files = sorted(p for p in models_dir.iterdir() if p.is_file() and p.suffix.lower() == ".onnx")
    onnx_files.sort(
        key=lambda p: (
            preferred.index(p.name.lower()) if p.name.lower() in preferred else len(preferred),
            p.name.lower(),
        )
    )
    pt_files = sorted(p for p in models_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pt")
    return onnx_files, pt_files


def _load_class_names_for_model(model_path: Path) -> dict[int, str]:
    """Load optional custom class-name JSON sidecar or fall back to COCO traffic map."""
    candidates = (
        model_path.with_suffix(".json"),
        model_path.parent / "classes.json",
    )
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        mapping: dict[int, str] = {}
        if isinstance(raw, list):
            for idx, name in enumerate(raw):
                mapping[idx] = str(name)
        elif isinstance(raw, dict):
            names_field = raw.get("names") if isinstance(raw.get("names"), (dict, list)) else raw
            if isinstance(names_field, list):
                for idx, name in enumerate(names_field):
                    mapping[idx] = str(name)
            elif isinstance(names_field, dict):
                for k, v in names_field.items():
                    try:
                        mapping[int(k)] = str(v)
                    except (TypeError, ValueError):
                        continue
        if mapping:
            return mapping
    return dict(COCO_TRAFFIC_CLASS_MAP)


def _nms_detections(
    dets: list[dict[str, Any]],
    iou_threshold: float = 0.45,
) -> list[dict[str, Any]]:
    """Class-agnostic/per-class greedy NMS on normalized detections."""
    if len(dets) <= 1:
        return dets
    ordered = sorted(dets, key=lambda d: float(d.get("confidence", 0.0)), reverse=True)
    kept: list[dict[str, Any]] = []
    for cand in ordered:
        cbox = tuple(cand["bbox"])
        suppressed = False
        for prev in kept:
            if prev["obj_class"] == cand["obj_class"] and _bbox_iou(cbox, tuple(prev["bbox"])) > iou_threshold:
                suppressed = True
                break
        if not suppressed:
            kept.append(cand)
    return kept


class YoloOnnxDetector:
    """Detector 1: Local YOLOv8 / YOLO11 ONNX inference via onnxruntime + numpy + Pillow."""

    engine_name = "yolo_onnx"

    def __init__(self, model_path: Path) -> None:
        if _ort is None or _np is None or _PILImage is None:
            raise RuntimeError("onnxruntime, numpy, and Pillow are required for YoloOnnxDetector.")
        self.model_path = Path(model_path)
        self.class_names = _load_class_names_for_model(self.model_path)
        self._session = _ort.InferenceSession(
            str(self.model_path),
            providers=["CPUExecutionProvider"],
        )
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        shape = inp.shape
        self.input_h = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) and shape[2] > 0 else 640
        self.input_w = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) and shape[3] > 0 else 640

    def detect(self, jpeg_bytes: bytes, confidence: float = 0.35) -> list[dict[str, Any]]:
        assert _np is not None and _PILImage is not None
        img = _PILImage.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        orig_w, orig_h = img.size
        if orig_w <= 0 or orig_h <= 0:
            return []

        # Letterbox resize preserving aspect ratio
        scale = min(self.input_w / orig_w, self.input_h / orig_h)
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        pad_x = (self.input_w - new_w) // 2
        pad_y = (self.input_h - new_h) // 2

        resized = img.resize((new_w, new_h), _PILImage.Resampling.BILINEAR)
        canvas = _PILImage.new("RGB", (self.input_w, self.input_h), (114, 114, 114))
        canvas.paste(resized, (pad_x, pad_y))

        arr = _np.asarray(canvas, dtype=_np.float32) / 255.0
        tensor = _np.transpose(arr, (2, 0, 1))[None, ...]

        outputs = self._session.run(None, {self._input_name: tensor})
        if not outputs:
            return []
        raw = outputs[0]
        if raw.ndim == 3:
            raw = raw[0]
        if raw.ndim != 2:
            return []

        # Standard YOLOv8/YOLO11 shape is (4 + num_classes, num_anchors), e.g. (84, 8400)
        if raw.shape[0] < raw.shape[1]:
            preds = raw.T  # -> (num_anchors, 4 + num_classes)
        else:
            preds = raw

        if preds.shape[1] < 5:
            return []

        boxes = preds[:, :4]
        scores_mat = preds[:, 4:]
        class_ids = _np.argmax(scores_mat, axis=1)
        confs = scores_mat[_np.arange(scores_mat.shape[0]), class_ids]

        keep_mask = confs >= float(confidence)
        if not _np.any(keep_mask):
            return []

        boxes = boxes[keep_mask]
        class_ids = class_ids[keep_mask]
        confs = confs[keep_mask]

        dets: list[dict[str, Any]] = []
        for idx in range(len(confs)):
            cid = int(class_ids[idx])
            raw_label = self.class_names.get(cid, "")
            if not raw_label:
                continue
            cx, cy, bw, bh = boxes[idx]
            # Un-letterbox back to normalized 0..1 image coordinates
            x1 = ((float(cx) - float(bw) * 0.5) - pad_x) / (orig_w * scale)
            y1 = ((float(cy) - float(bh) * 0.5) - pad_y) / (orig_h * scale)
            x2 = ((float(cx) + float(bw) * 0.5) - pad_x) / (orig_w * scale)
            y2 = ((float(cy) + float(bh) * 0.5) - pad_y) / (orig_h * scale)
            x1, y1, x2, y2 = _clamp01(x1), _clamp01(y1), _clamp01(x2), _clamp01(y2)
            if (x2 - x1) <= 0.005 or (y2 - y1) <= 0.005:
                continue
            dets.append(
                {
                    "obj_class": raw_label,
                    "confidence": float(confs[idx]),
                    "bbox": [x1, y1, x2, y2],
                }
            )

        return _nms_detections(dets, iou_threshold=0.45)


class UltralyticsYoloDetector:
    """Detector 2: Local Ultralytics YOLO wrapper (if `ultralytics` + model present)."""

    engine_name = "ultralytics"

    def __init__(self, model_path: Path) -> None:
        if _UltralyticsYOLO is None or _PILImage is None:
            raise RuntimeError("ultralytics and Pillow are required for UltralyticsYoloDetector.")
        self.model_path = Path(model_path)
        self._model = _UltralyticsYOLO(str(self.model_path))

    def detect(self, jpeg_bytes: bytes, confidence: float = 0.35) -> list[dict[str, Any]]:
        assert _PILImage is not None
        img = _PILImage.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        orig_w, orig_h = img.size
        if orig_w <= 0 or orig_h <= 0:
            return []
        results = self._model.predict(img, conf=float(confidence), verbose=False)
        dets: list[dict[str, Any]] = []
        for res in results or ():
            names = getattr(res, "names", {}) or {}
            boxes = getattr(res, "boxes", None)
            if boxes is None:
                continue
            xyxyn = getattr(boxes, "xyxyn", None)
            cls_arr = getattr(boxes, "cls", None)
            conf_arr = getattr(boxes, "conf", None)
            if xyxyn is None or cls_arr is None or conf_arr is None:
                continue
            for coords, cid, conf in zip(xyxyn.tolist(), cls_arr.tolist(), conf_arr.tolist()):
                raw_label = names.get(int(cid), "") if isinstance(names, dict) else ""
                if not raw_label:
                    continue
                dets.append(
                    {
                        "obj_class": str(raw_label),
                        "confidence": float(conf),
                        "bbox": [_clamp01(c) for c in coords[:4]],
                    }
                )
        return dets


def decode_jpeg_to_gray_grid(
    jpeg_bytes: bytes,
    width: int = 160,
    height: int = 90,
    ffmpeg_path: str | None = None,
) -> bytes | None:
    """Decode JPEG bytes into an exact `width * height` 8-bit grayscale buffer.

    Prefers Pillow if installed (zero subprocess overhead) and seamlessly uses
    FFmpeg (`image2pipe` -> `scale=160:90,format=gray`) with zero pip installs.
    """
    if not jpeg_bytes:
        return None
    expected = width * height

    if _PILImage is not None:
        try:
            img = _PILImage.open(io.BytesIO(jpeg_bytes)).convert("L").resize((width, height))
            raw = img.tobytes()
            if len(raw) == expected:
                return raw
        except Exception:
            pass

    ff = ffmpeg_path or shutil.which("ffmpeg")
    if not ff:
        return None

    cmd = [
        ff,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-i",
        "pipe:0",
        "-vf",
        f"scale={width}:{height},format=gray",
        "-f",
        "rawvideo",
        "-vframes",
        "1",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=jpeg_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            check=False,
        )
        if proc.returncode == 0 and len(proc.stdout) >= expected:
            return proc.stdout[:expected]
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _classify_motion_blob(
    norm_w: float,
    norm_h: float,
    norm_area: float,
) -> str:
    """Heuristically map a moving blob's geometry to one of the 8 canonical classes."""
    aspect = norm_w / max(1e-6, norm_h)

    # Tall upright narrow silhouette -> person
    if aspect < 0.72 and norm_area < 0.09:
        return "person"
    # Small slim two-wheeler proportions
    if norm_area < 0.012:
        return "bicycle" if aspect < 1.15 else "motorbike"
    # Very large elongated vehicle -> bus or truck
    if norm_area >= 0.085:
        return "bus" if aspect >= 1.85 else "truck"
    if norm_area >= 0.052:
        return "truck" if aspect >= 1.55 else "suv"
    # Medium vehicles: sedan / SUV / pickup
    if 0.75 <= aspect <= 1.48 and norm_area >= 0.018:
        return "suv"
    if aspect >= 2.05 and norm_area >= 0.020:
        return "pickup"
    return "car"


class MotionFallbackDetector:
    """Detector 3: Zero-dependency FFmpeg 160x90 grayscale motion-blob detector."""

    engine_name = "motion_fallback"

    def __init__(
        self,
        ffmpeg_path: str | None = None,
        src_width: int = 160,
        src_height: int = 90,
        grid_width: int = 80,
        grid_height: int = 45,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path or shutil.which("ffmpeg")
        self.src_width = src_width
        self.src_height = src_height
        self.grid_width = grid_width
        self.grid_height = grid_height
        self._bg: list[float] | None = None

    def reset(self) -> None:
        self._bg = None

    def _downsample_2x2(self, gray: bytes) -> list[int]:
        """Pool 160x90 grayscale buffer into compact 80x45 luma grid for low CPU."""
        sw, sh = self.src_width, self.src_height
        gw, gh = self.grid_width, self.grid_height
        if sw == gw and sh == gh:
            return list(gray)
        sx = sw // gw
        sy = sh // gh
        out = [0] * (gw * gh)
        idx = 0
        for gy in range(gh):
            row0 = (gy * sy) * sw
            row1 = row0 + sw if sy >= 2 else row0
            for gx in range(gw):
                c0 = gx * sx
                if sx >= 2 and sy >= 2:
                    out[idx] = (
                        gray[row0 + c0]
                        + gray[row0 + c0 + 1]
                        + gray[row1 + c0]
                        + gray[row1 + c0 + 1]
                    ) >> 2
                else:
                    out[idx] = gray[row0 + c0]
                idx += 1
        return out

    def detect_from_gray(
        self,
        gray_bytes: bytes,
        confidence: float = 0.35,
    ) -> list[dict[str, Any]]:
        """Run frame differencing + BFS connected components on a grayscale frame."""
        if len(gray_bytes) < self.src_width * self.src_height:
            return []

        grid = self._downsample_2x2(gray_bytes)
        gw, gh = self.grid_width, self.grid_height
        n_cells = gw * gh

        if self._bg is None or len(self._bg) != n_cells:
            self._bg = [float(v) for v in grid]
            return []

        diff_thresh = 14.0 + max(0.05, min(0.95, float(confidence))) * 26.0
        bg = self._bg
        mask = bytearray(n_cells)
        active_cells = 0

        for i in range(n_cells):
            val = float(grid[i])
            diff = abs(val - bg[i])
            if diff > diff_thresh:
                mask[i] = 1
                active_cells += 1
            # Slow EMA update so moving objects remain distinct while lighting adapts
            bg[i] = bg[i] * 0.88 + val * 0.12

        # Ignore full-frame exposure/cut flashes (>50% of image changing at once)
        if active_cells < 4 or active_cells > int(n_cells * 0.50):
            return []

        # 1-pass despeckle: keep foreground cells that have at least 1 active neighbor
        cleaned = bytearray(n_cells)
        for y in range(gh):
            row_off = y * gw
            for x in range(gw):
                pos = row_off + x
                if not mask[pos]:
                    continue
                if (
                    (x > 0 and mask[pos - 1])
                    or (x + 1 < gw and mask[pos + 1])
                    or (y > 0 and mask[pos - gw])
                    or (y + 1 < gh and mask[pos + gw])
                ):
                    cleaned[pos] = 1

        visited = bytearray(n_cells)
        dets: list[dict[str, Any]] = []
        queue: collections.deque[int] = collections.deque()

        for start in range(n_cells):
            if not cleaned[start] or visited[start]:
                continue
            visited[start] = 1
            queue.append(start)

            min_x = gw
            min_y = gh
            max_x = 0
            max_y = 0
            area_cells = 0

            while queue:
                pos = queue.popleft()
                cy, cx = divmod(pos, gw)
                area_cells += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy

                # 8-connected neighborhood to merge slightly split moving blobs
                for ny in (cy - 1, cy, cy + 1):
                    if ny < 0 or ny >= gh:
                        continue
                    nrow = ny * gw
                    for nx in (cx - 1, cx, cx + 1):
                        if nx < 0 or nx >= gw:
                            continue
                        npos = nrow + nx
                        if cleaned[npos] and not visited[npos]:
                            visited[npos] = 1
                            queue.append(npos)

            if area_cells < 4:
                continue

            x1 = min_x / gw
            y1 = min_y / gh
            x2 = (max_x + 1) / gw
            y2 = (max_y + 1) / gh
            bw = x2 - x1
            bh = y2 - y1
            norm_area = bw * bh
            if norm_area < 0.0025 or norm_area > 0.45:
                continue

            obj_class = _classify_motion_blob(bw, bh, norm_area)
            fill_ratio = area_cells / max(1.0, float((max_x - min_x + 1) * (max_y - min_y + 1)))
            conf = max(0.35, min(0.85, 0.35 + fill_ratio * 0.45))
            dets.append(
                {
                    "obj_class": obj_class,
                    "confidence": round(conf, 3),
                    "bbox": [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)],
                }
            )

        return dets

    def detect(self, jpeg_bytes: bytes, confidence: float = 0.35) -> list[dict[str, Any]]:
        gray = decode_jpeg_to_gray_grid(
            jpeg_bytes,
            width=self.src_width,
            height=self.src_height,
            ffmpeg_path=self.ffmpeg_path,
        )
        if gray is None:
            return []
        return self.detect_from_gray(gray, confidence=confidence)


# ---------------------------------------------------------------------------
# AnalyticsManager: 1 lightweight background thread per monitored camera
# ---------------------------------------------------------------------------

def _get_camera_worker(camera_manager: Any, cam_id: str) -> Any:
    """Safely obtain an active CameraWorker without spawning any extra stream."""
    if camera_manager is None:
        return None
    getter = getattr(camera_manager, "get_worker", None)
    if callable(getter):
        try:
            return getter(cam_id)
        except Exception:
            return None
    lock = getattr(camera_manager, "_lock", None)
    workers = getattr(camera_manager, "_workers", None)
    if isinstance(workers, dict):
        if lock is not None:
            with lock:
                return workers.get(cam_id)
        return workers.get(cam_id)
    return None


class _CameraAnalyticsWorker:
    """Dedicated lightweight analytics loop consuming frames from one camera."""

    def __init__(
        self,
        cam_id: str,
        camera_manager: Any,
        storage: AnalyticsStorage,
        config: dict[str, Any],
        detector_fn: Callable[[bytes, float], list[dict[str, Any]]],
        engine_name: str,
        target_fps: float = 5.0,
    ) -> None:
        self.cam_id = cam_id
        self.camera_manager = camera_manager
        self.storage = storage
        self.engine_name = engine_name
        self.target_fps = max(0.5, min(30.0, float(target_fps)))

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._config: dict[str, Any] = normalize_analytics_config(config)
        self._detector_fn = detector_fn
        self._tracker = LineCrossingTracker(
            line=self._config["line"],
            invert_direction=self._config["invert_direction"],
            count_people=self._config["count_people"],
            count_vehicles=self._config["count_vehicles"],
            estimate_subtypes=self._config["estimate_subtypes"],
        )

        self._active_tracks: list[dict[str, Any]] = []
        self._fps: float = 0.0
        self._last_error: str | None = None
        self._last_prune_ts: float = time.monotonic()

        self._thread = threading.Thread(
            target=self._run,
            name=f"analytics-{self.cam_id}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 2.5) -> None:
        self._stop_event.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=timeout)

    def is_running(self) -> bool:
        return not self._stop_event.is_set() and self._thread.is_alive()

    def update_config(self, new_config: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._config = normalize_analytics_config(new_config, base=self._config)
            self._tracker.update_config(
                line=self._config["line"],
                invert_direction=self._config["invert_direction"],
                count_people=self._config["count_people"],
                count_vehicles=self._config["count_vehicles"],
                estimate_subtypes=self._config["estimate_subtypes"],
            )
            return copy.deepcopy(self._config)

    def reset_tracker(self) -> None:
        with self._lock:
            self._tracker.reset()
            self._active_tracks = []

    def snapshot_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.is_running(),
                "engine": self.engine_name,
                "config": copy.deepcopy(self._config),
                "active_tracks": copy.deepcopy(self._active_tracks),
                "fps": round(self._fps, 2),
                "last_error": self._last_error,
            }

    def _next_frame(self, last_seq: int) -> tuple[bytes | None, int, bool]:
        worker = _get_camera_worker(self.camera_manager, self.cam_id)
        if worker is not None:
            wait_fn = getattr(worker, "wait_for_frame", None)
            if callable(wait_fn):
                frame, seq = wait_fn(last_seq, timeout=0.35)
                if frame is not None:
                    return frame, int(seq), True
                return None, last_seq, True
            latest = getattr(worker, "latest_frame", None)
            seq = int(getattr(worker, "frame_seq", last_seq + 1))
            if latest is not None and seq != last_seq:
                return latest, seq, False
            return None, last_seq, False

        # Fallback if a mock camera_manager only provides get_snapshot()
        snap_fn = getattr(self.camera_manager, "get_snapshot", None)
        if callable(snap_fn):
            try:
                frame = snap_fn(self.cam_id, timeout=0.5)
                if frame:
                    return frame, last_seq + 1, False
            except Exception:
                pass
        return None, last_seq, False

    def _run(self) -> None:
        min_interval = 1.0 / self.target_fps
        last_seq = 0
        last_proc_t = 0.0

        while not self._stop_event.is_set():
            frame, new_seq, did_wait = self._next_frame(last_seq)
            if frame is None:
                if not did_wait:
                    self._stop_event.wait(timeout=0.1)
                continue
            last_seq = new_seq

            now_m = time.monotonic()
            if last_proc_t > 0.0:
                elapsed = now_m - last_proc_t
                if elapsed < min_interval:
                    self._stop_event.wait(timeout=min_interval - elapsed)
                    if self._stop_event.is_set():
                        break
                    now_m = time.monotonic()

            with self._lock:
                conf_thresh = float(self._config.get("confidence", 0.35))

            try:
                dets = self._detector_fn(frame, conf_thresh)
                with self._lock:
                    events, tracks = self._tracker.update(dets)
                    self._active_tracks = tracks
                    self._last_error = None
                for ev in events:
                    self.storage.record_crossing(
                        camera_id=self.cam_id,
                        direction=ev["direction"],
                        obj_class=ev["obj_class"],
                        confidence=ev.get("confidence", 1.0),
                        track_id=ev.get("track_id", 0),
                    )
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)

            step_t = time.monotonic()
            if last_proc_t > 0.0:
                dt = max(1e-3, step_t - last_proc_t)
                inst_fps = 1.0 / dt
                with self._lock:
                    self._fps = inst_fps if self._fps <= 0.0 else (self._fps * 0.7 + inst_fps * 0.3)
            last_proc_t = step_t

            # Periodic 24-hour retention pruning once per hour
            if step_t - self._last_prune_ts >= 3600.0:
                self._last_prune_ts = step_t
                try:
                    self.storage.prune_old_events(max_age_hours=24.0)
                except Exception:
                    pass


class AnalyticsManager:
    """Coordinates 24/7 background traffic & people counting workers across cameras."""

    def __init__(
        self,
        camera_manager: Any,
        storage: AnalyticsStorage,
        models_dir: str | Path | None = None,
        detector_fn: Callable[[bytes, float], list[dict[str, Any]]] | None = None,
        engine_name: str | None = None,
        target_fps: float = 5.0,
    ) -> None:
        self.camera_manager = camera_manager
        self.storage = storage
        self.models_dir = Path(models_dir).resolve() if models_dir is not None else DEFAULT_MODELS_DIR
        self._custom_detector_fn = detector_fn
        self._custom_engine_name = engine_name
        self.target_fps = target_fps

        self._lock = threading.RLock()
        self._workers: dict[str, _CameraAnalyticsWorker] = {}
        self._shared_ai_detector: Any = None
        self._shared_ai_engine_name: str | None = None

    def _ffmpeg_path(self) -> str | None:
        ff = getattr(self.camera_manager, "ffmpeg_path", None)
        return str(ff) if ff else shutil.which("ffmpeg")

    def get_capabilities(self) -> dict[str, Any]:
        """Report detected local AI engines, active monitored cameras, and classes."""
        onnx_files, pt_files = _discover_model_files(self.models_dir)
        ffmpeg_path = self._ffmpeg_path()

        has_ort = _ort is not None
        has_np = _np is not None
        has_pil = _PILImage is not None
        has_ultra = _UltralyticsYOLO is not None

        yolo_onnx_ready = bool(has_ort and has_np and has_pil and onnx_files)
        ultra_ready = bool(has_ultra and has_pil and (pt_files or onnx_files))
        motion_ready = bool(ffmpeg_path or has_pil)

        if self._custom_detector_fn is not None:
            active_default = self._custom_engine_name or "custom"
        elif yolo_onnx_ready:
            active_default = "yolo_onnx"
        elif ultra_ready:
            active_default = "ultralytics"
        else:
            active_default = "motion_fallback"

        with self._lock:
            active_cams = sorted(
                cid for cid, w in self._workers.items() if w.is_running()
            )

        return {
            "mode": "local",
            "backend_supported": True,
            "browser_ai_supported": True,
            "engines": {
                "active_default": active_default,
                "yolo_onnx": {
                    "available": yolo_onnx_ready,
                    "onnxruntime": has_ort,
                    "numpy": has_np,
                    "pillow": has_pil,
                    "model_path": onnx_files[0].name if onnx_files else None,
                    "models_found": [p.name for p in onnx_files],
                },
                "ultralytics": {
                    "available": ultra_ready,
                    "model_path": (pt_files[0].name if pt_files else (onnx_files[0].name if onnx_files else None)),
                },
                "motion_fallback": {
                    "available": motion_ready,
                    "ffmpeg": bool(ffmpeg_path),
                },
            },
            "active_cameras": active_cams,
            "classes": list(ALL_CLASSES),
        }

    def _build_detector_for_worker(
        self,
    ) -> tuple[Callable[[bytes, float], list[dict[str, Any]]], str]:
        if self._custom_detector_fn is not None:
            return self._custom_detector_fn, (self._custom_engine_name or "custom")

        onnx_files, pt_files = _discover_model_files(self.models_dir)

        # Prefer YOLO ONNX (Detector 1)
        if _ort is not None and _np is not None and _PILImage is not None and onnx_files:
            try:
                with self._lock:
                    if self._shared_ai_detector is None or self._shared_ai_engine_name != "yolo_onnx":
                        self._shared_ai_detector = YoloOnnxDetector(onnx_files[0])
                        self._shared_ai_engine_name = "yolo_onnx"
                    det = self._shared_ai_detector
                return det.detect, "yolo_onnx"
            except Exception:
                pass

        # Fallback to Ultralytics YOLO (Detector 2)
        if _UltralyticsYOLO is not None and _PILImage is not None and (pt_files or onnx_files):
            try:
                model_file = pt_files[0] if pt_files else onnx_files[0]
                with self._lock:
                    if self._shared_ai_detector is None or self._shared_ai_engine_name != "ultralytics":
                        self._shared_ai_detector = UltralyticsYoloDetector(model_file)
                        self._shared_ai_engine_name = "ultralytics"
                    det = self._shared_ai_detector
                return det.detect, "ultralytics"
            except Exception:
                pass

        # Zero-dependency FFmpeg Motion-Blob Fallback (Detector 3) — per-camera background model
        motion_det = MotionFallbackDetector(ffmpeg_path=self._ffmpeg_path())
        return motion_det.detect, "motion_fallback"

    def start_camera(
        self,
        cam_id: str,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start (or update) 24/7 background counting for `cam_id`."""
        saved = self.storage.get_config(cam_id)
        merged = normalize_analytics_config(config, base=saved)
        self.storage.save_config(cam_id, merged)

        with self._lock:
            existing = self._workers.get(cam_id)
            if existing is not None and existing.is_running():
                existing.update_config(merged)
                return self.get_camera_analytics(cam_id)

            det_fn, eng_name = self._build_detector_for_worker()
            worker = _CameraAnalyticsWorker(
                cam_id=cam_id,
                camera_manager=self.camera_manager,
                storage=self.storage,
                config=merged,
                detector_fn=det_fn,
                engine_name=eng_name,
                target_fps=self.target_fps,
            )
            self._workers[cam_id] = worker
            worker.start()

        return self.get_camera_analytics(cam_id)

    def stop_camera(self, cam_id: str) -> dict[str, Any]:
        """Stop background counting for `cam_id` cleanly."""
        with self._lock:
            worker = self._workers.pop(cam_id, None)
        if worker is not None:
            worker.stop()
        return self.get_camera_analytics(cam_id)

    def update_line(
        self,
        cam_id: str,
        line: dict[str, Any] | None = None,
        invert_direction: bool | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update the virtual counting line / direction / options for `cam_id`."""
        patch: dict[str, Any] = {}
        if isinstance(extra_config, dict):
            patch.update(extra_config)
        if line is not None:
            patch["line"] = line
        if invert_direction is not None:
            patch["invert_direction"] = bool(invert_direction)

        saved = self.storage.get_config(cam_id)
        merged = normalize_analytics_config(patch, base=saved)
        self.storage.save_config(cam_id, merged)

        with self._lock:
            worker = self._workers.get(cam_id)
            if worker is not None:
                worker.update_config(merged)

        return self.get_camera_analytics(cam_id)

    def reset_camera(self, cam_id: str) -> dict[str, Any]:
        """Clear all recorded counts for `cam_id` and reset live tracker state."""
        self.storage.reset_camera(cam_id)
        with self._lock:
            worker = self._workers.get(cam_id)
            if worker is not None:
                worker.reset_tracker()
        return self.get_camera_analytics(cam_id)

    def get_camera_analytics(
        self,
        cam_id: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return live worker status, config, active tracks, FPS, and 1m/15m/30m/1h windows."""
        with self._lock:
            worker = self._workers.get(cam_id)
            if worker is not None:
                state = worker.snapshot_state()
            else:
                saved = self.storage.get_config(cam_id)
                cfg = normalize_analytics_config(saved)
                default_engine = self.get_capabilities()["engines"]["active_default"]
                state = {
                    "running": False,
                    "engine": default_engine,
                    "config": cfg,
                    "active_tracks": [],
                    "fps": 0.0,
                    "last_error": None,
                }

        windows = self.storage.get_window_stats(cam_id, now=now)
        return {
            "camera_id": cam_id,
            "running": bool(state["running"]),
            "engine": str(state["engine"]),
            "config": state["config"],
            "windows": windows,
            "active_tracks": state["active_tracks"],
            "fps": float(state["fps"]),
            "last_error": state["last_error"],
        }

    def stop_all(self) -> None:
        """Cleanly terminate all background analytics worker threads."""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w._stop_event.set()
        for w in workers:
            w.stop(timeout=2.0)
