"""Read-only overhead camera measurements. All coordinates stay camera-local until calibrated."""

from __future__ import annotations

import math
import json
from pathlib import Path

import cv2
import numpy as np


def detect_foreground_candidates(frame, background=None, *, min_area=300):
    """Find large non-belt contours; these are visual candidates, not class labels."""
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) != 3:
        raise ValueError("A BGR camera frame is required.")
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    belt = cv2.inRange(hsv, (35, 35, 20), (95, 255, 255))
    foreground = cv2.bitwise_not(belt)
    if background is not None:
        if background.shape != frame.shape:
            raise ValueError("Background frame size differs from current camera frame.")
        difference = cv2.absdiff(frame, background)
        delta = cv2.cvtColor(difference, cv2.COLOR_BGR2GRAY)
        _, changed = cv2.threshold(delta, 30, 255, cv2.THRESH_BINARY)
        foreground = cv2.bitwise_and(foreground, changed)
    kernel = np.ones((5, 5), np.uint8)
    foreground = cv2.morphologyEx(foreground, cv2.MORPH_OPEN, kernel)
    foreground = cv2.morphologyEx(foreground, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(foreground, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < min_area or area > width * height * 0.25:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if x <= 1 or y <= 1 or x + w >= width - 1 or y + h >= height - 1:
            continue
        (cx, cy), (side_a, side_b), angle = cv2.minAreaRect(contour)
        if min(side_a, side_b) < 5:
            continue
        aspect = max(side_a, side_b) / min(side_a, side_b)
        fill_ratio = float(area / (side_a * side_b))
        major_angle = angle if side_a >= side_b else angle + 90
        major_angle = (major_angle + 90) % 180 - 90
        found.append({
            "pixel_x": round(float(cx), 2), "pixel_y": round(float(cy), 2),
            "theta_deg": round(float(major_angle), 2),
            "theta_usable": aspect >= 1.3 and fill_ratio >= 0.75,
            "area_px2": round(float(area), 1),
            "bounding_box": [int(x), int(y), int(w), int(h)],
        })
    return sorted(found, key=lambda item: item["area_px2"], reverse=True)


class SingleObjectTracker:
    """Report velocity only for consecutive, unambiguous, time-separated samples."""

    def __init__(self, *, max_gap_seconds=1.0, max_step_px=160.0):
        self.max_gap_seconds = max_gap_seconds
        self.max_step_px = max_step_px
        self.previous = None

    def reset(self):
        self.previous = None

    def update(self, candidates, captured_at, sequence):
        if len(candidates) != 1:
            self.reset()
            return None
        current = dict(candidates[0])
        current["velocity_px_s"] = None
        previous = self.previous
        if previous is not None and previous["sequence"] == sequence:
            return current
        if previous is not None:
            elapsed = captured_at - previous["captured_at"]
            dx = current["pixel_x"] - previous["pixel_x"]
            dy = current["pixel_y"] - previous["pixel_y"]
            if 0 < elapsed <= self.max_gap_seconds and math.hypot(dx, dy) <= self.max_step_px:
                current["velocity_px_s"] = {
                    "x": round(dx / elapsed, 2), "y": round(dy / elapsed, 2),
                    "speed": round(math.hypot(dx, dy) / elapsed, 2),
                }
        self.previous = {"pixel_x": current["pixel_x"], "pixel_y": current["pixel_y"],
                         "captured_at": captured_at, "sequence": sequence}
        return current


def project_point(matrix, x, y):
    point = np.asarray(matrix, dtype=float) @ np.array([x, y, 1.0])
    if not np.isfinite(point).all() or abs(point[2]) < 1e-9:
        raise ValueError("The calibration cannot project this point.")
    return [round(float(point[0] / point[2]), 3), round(float(point[1] / point[2]), 3)]


def fit_plane_calibration(points):
    if not isinstance(points, list) or len(points) < 4:
        raise ValueError("At least four pixel/world point pairs are required.")
    try:
        pixels = np.asarray([point["pixel"] for point in points], dtype=float)
        worlds = np.asarray([point["world_mm"] for point in points], dtype=float)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Each point needs pixel and world_mm XY pairs.") from error
    if pixels.shape != (len(points), 2) or worlds.shape != pixels.shape or not np.isfinite(pixels).all() or not np.isfinite(worlds).all():
        raise ValueError("Calibration coordinates must be finite XY pairs.")
    if len(np.unique(pixels, axis=0)) < 4 or len(np.unique(worlds, axis=0)) < 4:
        raise ValueError("Calibration points must be distinct.")
    if cv2.contourArea(cv2.convexHull(pixels.astype(np.float32))) < 100 or cv2.contourArea(cv2.convexHull(worlds.astype(np.float32))) < 1:
        raise ValueError("Calibration points must span a two-dimensional area.")
    matrix, _ = cv2.findHomography(pixels, worlds, 0)
    if matrix is None or not np.isfinite(matrix).all():
        raise ValueError("Could not fit a planar calibration.")
    errors = [math.dist(project_point(matrix, *pixel), world) for pixel, world in zip(pixels, worlds)]
    return matrix.tolist(), round(float(max(errors)), 3)


def world_measurement(matrix, candidate):
    cx, cy = candidate["pixel_x"], candidate["pixel_y"]
    x, y = project_point(matrix, cx, cy)
    result = {"x_mm": x, "y_mm": y, "theta_deg": None, "velocity_mm_s": None}
    if candidate.get("theta_usable"):
        theta = math.radians(candidate["theta_deg"])
        endpoint = project_point(matrix, cx + 10 * math.cos(theta), cy + 10 * math.sin(theta))
        result["theta_deg"] = round(math.degrees(math.atan2(endpoint[1] - y, endpoint[0] - x)), 2)
    history = candidate.get("recent_positions")
    if history and len(history) >= 4 and history[-1][0] - history[0][0] >= 0.2:
        projected = [(float(t), *project_point(matrix, px, py)) for t, px, py in history]
        mean_t = sum(row[0] for row in projected) / len(projected)
        variance = sum((row[0] - mean_t) ** 2 for row in projected)
        if variance > 0:
            mean_x = sum(row[1] for row in projected) / len(projected)
            mean_y = sum(row[2] for row in projected) / len(projected)
            vx = sum((t - mean_t) * (px - mean_x) for t, px, _ in projected) / variance
            vy = sum((t - mean_t) * (py - mean_y) for t, _, py in projected) / variance
            result["velocity_mm_s"] = {"x": round(vx, 2), "y": round(vy, 2),
                                       "speed": round(math.hypot(vx, vy), 2)}
    velocity = candidate.get("velocity_px_s")
    if result["velocity_mm_s"] is None and velocity:
        offset = project_point(matrix, cx + velocity["x"] * 0.01, cy + velocity["y"] * 0.01)
        vx, vy = round((offset[0] - x) * 100, 2), round((offset[1] - y) * 100, 2)
        result["velocity_mm_s"] = {"x": vx, "y": vy, "speed": round(math.hypot(vx, vy), 2)}
    return result


class OverheadCalibrationStore:
    """Per-camera calibration and held-out checks, separate from arm profiles."""

    def __init__(self, project_root):
        self.path = Path(project_root) / "overhead_measurement_calibrations.json"

    def read(self):
        if not self.path.exists():
            return {"version": 1, "devices": {}}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("devices"), dict):
            raise ValueError("Overhead calibration file is invalid.")
        return data

    def get(self, device_id):
        return self.read()["devices"].get(device_id)

    def put(self, device_id, record):
        data = self.read()
        data["devices"][device_id] = record
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def add_validation(self, device_id, result):
        data = self.read()
        record = data["devices"].get(device_id)
        if not isinstance(record, dict):
            raise ValueError("No calibration exists for this camera.")
        record.setdefault("validations", []).append(result)
        self.put(device_id, record)

    def add_speed_validation(self, device_id, result):
        record = self.get(device_id)
        if not isinstance(record, dict):
            raise ValueError("No calibration exists for this camera.")
        record.setdefault("speed_validations", []).append(result)
        self.put(device_id, record)
