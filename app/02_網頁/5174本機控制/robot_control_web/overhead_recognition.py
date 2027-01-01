"""YOLO box association and camera-local cargo tracking; no robot commands."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import cv2
import numpy as np
from .overhead_models import BUILTIN_MAPPING


CARGO_CLASSES = frozenset({"correction-tape", "eraser"})
NG_TAPE_CLASS = "ng-correcton-tape"  # The supplied model's exact class spelling.


class YoloCargoDetector:
    """Load the local project checkpoint once and normalize Ultralytics boxes."""

    def __init__(self, model_path):
        from ultralytics import YOLO

        self.model = YOLO(str(model_path))

    def predict(self, frame, roi=None):
        height, width = frame.shape[:2]
        if roi is None:
            x1, y1, x2, y2 = 0, 0, width, height
        else:
            x1, y1, x2, y2 = [int(value) for value in roi]
            if not 0 <= x1 < x2 <= width or not 0 <= y1 < y2 <= height:
                raise ValueError("Recognition ROI must fit within the current frame.")
        results = self.model.predict(frame[y1:y2, x1:x2], conf=0.25, imgsz=640,
                                     device="cpu", verbose=False)
        detections = []
        for result in results:
            for box in result.boxes:
                label = str(result.names[int(box.cls[0])]).strip().lower()
                left, top, right, bottom = [float(value) for value in box.xyxy[0].tolist()]
                detections.append({"class_name": label, "confidence": round(float(box.conf[0]), 3),
                                   "xyxy": [round(left + x1, 2), round(top + y1, 2),
                                            round(right + x1, 2), round(bottom + y1, 2)]})
        return detections


def _intersection(first, second):
    x1 = max(first[0], second[0])
    y1 = max(first[1], second[1])
    x2 = min(first[2], second[2])
    y2 = min(first[3], second[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def associate_detections(boxes, class_mapping=None):
    """Attach small defect boxes to whole-product boxes, never use them as centers."""
    mapping = {name.strip().lower(): value for name, value in
               (class_mapping if class_mapping is not None else BUILTIN_MAPPING).items()}
    products = []
    defects = []
    for box in boxes:
        xyxy = [float(value) for value in box["xyxy"]]
        if len(xyxy) != 4 or xyxy[2] <= xyxy[0] or xyxy[3] <= xyxy[1]:
            continue
        label = str(box["class_name"]).strip().lower()
        assignment = mapping.get(label, {"role": "ignore"})
        role = assignment["role"]
        normalized = {"class_name": label, "confidence": float(box["confidence"]), "xyxy": xyxy}
        if role in ("product", "defective_product"):
            x1, y1, x2, y2 = xyxy
            products.append({"class_name": assignment["product"],
                             "raw_class_name": label, "confidence": normalized["confidence"],
                             "pixel_x": round((x1 + x2) / 2, 2), "pixel_y": round((y1 + y2) / 2, 2),
                             "bounding_box": [round(x1), round(y1), round(x2 - x1), round(y2 - y1)],
                             "xyxy": xyxy, "defective": role == "defective_product", "defect_boxes": []})
        elif role == "defect":
            defects.append(normalized)
    merged = []
    for product in sorted(products, key=lambda row: (row["defective"], row["confidence"]), reverse=True):
        duplicate = None
        box = product["xyxy"]
        area = (box[2] - box[0]) * (box[3] - box[1])
        for existing in merged:
            other = existing["xyxy"]
            other_area = (other[2] - other[0]) * (other[3] - other[1])
            overlap = _intersection(box, other)
            if product["class_name"] == existing["class_name"] and overlap / (area + other_area - overlap) >= 0.70:
                duplicate = existing
                break
        if duplicate is None:
            merged.append(product)
        else:
            duplicate["defective"] |= product["defective"]
    products = merged
    unmatched = []
    for defect in defects:
        box = defect["xyxy"]
        area = (box[2] - box[0]) * (box[3] - box[1])
        choices = []
        for index, product in enumerate(products):
            cargo = product["xyxy"]
            cargo_area = (cargo[2] - cargo[0]) * (cargo[3] - cargo[1])
            coverage = _intersection(box, cargo) / area
            if area < cargo_area * 0.65 and coverage >= 0.65:
                choices.append((coverage, index))
        if not choices:
            unmatched.append(defect)
            continue
        product = products[max(choices)[1]]
        product["defective"] = True
        product["defect_boxes"].append(defect)
    for product in products:
        del product["xyxy"]
    return products, unmatched


def estimate_orientation(frame, xyxy, background=None):
    """Return undirected major-axis angle in image coordinates, or None."""
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = [round(float(value)) for value in xyxy]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(width, x2), min(height, y2)
    if x2 - x1 < 10 or y2 - y1 < 10:
        return None
    crop = frame[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    green = cv2.inRange(hsv, (35, 35, 20), (95, 255, 255))
    mask = cv2.bitwise_not(green)
    if background is not None and background.shape == frame.shape:
        delta = cv2.cvtColor(cv2.absdiff(crop, background[y1:y2, x1:x2]), cv2.COLOR_BGR2GRAY)
        _, changed = cv2.threshold(delta, 25, 255, cv2.THRESH_BINARY)
        mask = cv2.bitwise_and(mask, changed)
    kernel = np.ones((3, 3), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour)
    if area < 100 or area < crop.shape[0] * crop.shape[1] * 0.10:
        return None
    (_, _), (side_a, side_b), angle = cv2.minAreaRect(contour)
    if min(side_a, side_b) < 5 or max(side_a, side_b) / min(side_a, side_b) < 1.25:
        return None
    if area / (side_a * side_b) < 0.50:
        return None
    major = angle if side_a >= side_b else angle + 90
    return round((major + 90) % 180 - 90, 2)


def _velocity(history):
    if len(history) < 4 or history[-1][0] - history[0][0] < 0.2:
        return None
    mean_t = sum(row[0] for row in history) / len(history)
    denominator = sum((row[0] - mean_t) ** 2 for row in history)
    if denominator <= 0:
        return None
    mean_x = sum(row[1] for row in history) / len(history)
    mean_y = sum(row[2] for row in history) / len(history)
    vx = sum((t - mean_t) * (x - mean_x) for t, x, _ in history) / denominator
    vy = sum((t - mean_t) * (y - mean_y) for t, _, y in history) / denominator
    return {"x": round(vx, 2), "y": round(vy, 2), "speed": round(math.hypot(vx, vy), 2)}


def _smoothed_axis(angles):
    """Average an undirected long axis without a false jump at ±90 degrees."""
    sine = sum(math.sin(math.radians(2 * angle)) for angle in angles)
    cosine = sum(math.cos(math.radians(2 * angle)) for angle in angles)
    return round((math.degrees(math.atan2(sine, cosine)) / 2 + 90) % 180 - 90, 2)


class CargoTracker:
    """Track whole objects; count each confirmed track once per camera session."""

    def __init__(self, *, min_hits=3, max_step_px=160.0, max_gap_seconds=0.8):
        self.min_hits = min_hits
        self.max_step_px = max_step_px
        self.max_gap_seconds = max_gap_seconds
        self._next_id = 1
        self._tracks = {}
        self._rows = {}

    def reset(self):
        self._tracks.clear()
        self._rows.clear()
        self._next_id = 1

    def update(self, items, captured_at, sequence):
        if not math.isfinite(captured_at):
            raise ValueError("Capture time must be finite.")
        options = []
        for item_index, item in enumerate(items):
            for track_id, track in self._tracks.items():
                elapsed = captured_at - track["captured_at"]
                if item["class_name"] != track["class_name"] or not 0 < elapsed <= self.max_gap_seconds:
                    continue
                distance = math.hypot(item["pixel_x"] - track["pixel_x"], item["pixel_y"] - track["pixel_y"])
                if distance <= self.max_step_px:
                    options.append((distance, item_index, track_id))
        chosen = {}
        used_tracks = set()
        for _, item_index, track_id in sorted(options):
            if item_index not in chosen and track_id not in used_tracks:
                chosen[item_index] = track_id
                used_tracks.add(track_id)
        result = []
        for index, source in enumerate(items):
            item = dict(source)
            track_id = chosen.get(index)
            if track_id is None:
                track_id = self._next_id
                self._next_id += 1
                track = {"class_name": item["class_name"], "hits": 0, "history": [],
                         "angles": [], "defective": False}
                self._tracks[track_id] = track
            else:
                track = self._tracks[track_id]
            if track.get("sequence") == sequence:
                continue
            track["sequence"] = sequence
            track["captured_at"] = captured_at
            track["pixel_x"] = item["pixel_x"]
            track["pixel_y"] = item["pixel_y"]
            track["hits"] += 1
            track["defective"] |= bool(item["defective"])
            track["history"].append([captured_at, item["pixel_x"], item["pixel_y"]])
            del track["history"][:-12]
            if item.get("theta_usable") and item.get("theta_deg") is not None:
                track["angles"].append(float(item["theta_deg"]))
                del track["angles"][:-8]
                item["theta_deg"] = _smoothed_axis(track["angles"])
            item["theta_sample_count"] = len(track["angles"])
            item["track_id"] = track_id
            item["defective"] = track["defective"]
            item["recent_positions"] = track["history"].copy()
            item["velocity_px_s"] = _velocity(track["history"])
            result.append(item)
            if track["hits"] >= self.min_hits:
                recorded_at = self._rows.get(track_id, {}).get("recorded_at_utc") or datetime.now(timezone.utc).isoformat()
                self._rows[track_id] = {"track_id": track_id, "class_name": item["class_name"],
                                        "defective": track["defective"], "confidence": item["confidence"],
                                        "recorded_at_utc": recorded_at,
                                        "captured_at_monotonic": captured_at, "pixel_x": item["pixel_x"],
                                        "pixel_y": item["pixel_y"], "theta_deg": item.get("theta_deg"),
                                        "theta_usable": item.get("theta_usable", False),
                                        "velocity_px_s": item["velocity_px_s"],
                                        "recent_positions": item["recent_positions"]}
        for track_id, track in list(self._tracks.items()):
            if captured_at - track["captured_at"] > self.max_gap_seconds:
                del self._tracks[track_id]
        return result

    def rows(self):
        return list(self._rows.values())

    def counts(self):
        rows = self._rows.values()
        values = {"good": 0, "defect": 0, "total": len(self._rows)}
        for row in rows:
            values[row["class_name"]] = values.get(row["class_name"], 0) + 1
            values["defect" if row["defective"] else "good"] += 1
        return values
