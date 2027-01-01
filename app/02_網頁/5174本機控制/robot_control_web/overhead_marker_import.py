"""Validate 01's device-bound markers before 02 stores a planar calibration."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time

from .camera_profile import camera_marker_filename
from .overhead_measurement import fit_plane_calibration, project_point


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def read_marker_source(project_root: Path, camera_id: int, device_id: str):
    path = Path(project_root) / camera_marker_filename(device_id)
    if not path.exists():
        raise FileNotFoundError("No 01 marker file exists for this camera device. Mark and save it in 01 first.")
    raw = path.read_bytes()
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("01 marker file is not valid JSON.") from error
    if not isinstance(payload, dict):
        raise ValueError("01 marker file must contain an object.")
    if payload.get("device_id") != device_id:
        raise ValueError("01 marker file has a missing or different device identity.")
    saved_index = payload.get("camera_index")
    if not isinstance(saved_index, int) or isinstance(saved_index, bool) or saved_index < 0:
        raise ValueError("01 marker file has no valid recorded camera index.")
    width, height = payload.get("image_width"), payload.get("image_height")
    if (not isinstance(width, int) or isinstance(width, bool) or width <= 0 or
            not isinstance(height, int) or isinstance(height, bool) or height <= 0):
        raise ValueError("01 marker file has no valid image size.")
    if payload.get("world_unit") != "mm":
        raise ValueError("01 marker coordinates must use millimetres.")
    observations = payload.get("marker_observations")
    if not isinstance(observations, list):
        raise ValueError("01 marker file has no marker list.")
    points = []
    used_ids = set()
    for row in observations:
        if not isinstance(row, dict):
            raise ValueError("Each 01 marker must be an object.")
        marker_id = row.get("id")
        if not isinstance(marker_id, str) or not marker_id.strip() or marker_id in used_ids:
            raise ValueError("01 marker IDs must be unique non-empty strings.")
        used_ids.add(marker_id)
        u = _finite(row.get("pixel_u"), "pixel_u")
        v = _finite(row.get("pixel_v"), "pixel_v")
        x = _finite(row.get("world_x_mm"), "world_x_mm")
        y = _finite(row.get("world_y_mm"), "world_y_mm")
        if not (0 <= u < width and 0 <= v < height):
            raise ValueError("01 marker pixel is outside the saved image.")
        points.append({"id": marker_id, "pixel": [u, v], "world_mm": [x, y]})
    return {"camera_id": camera_id, "saved_camera_index": saved_index,
            "device_id": device_id, "frame_size": [width, height],
            "points": points, "source_file": path.name,
            "source_sha256": hashlib.sha256(raw).hexdigest()}


def build_calibration_from_markers(source, holdout_id: str):
    points = source["points"]
    if len(points) < 5:
        raise ValueError("At least five 01 markers are required for fitting and an independent check.")
    held_out = next((point for point in points if point["id"] == holdout_id), None)
    if held_out is None:
        raise ValueError("Select a valid holdout marker from the 01 marker list.")
    fit_points = [point for point in points if point["id"] != holdout_id]
    if any(math.dist(held_out["pixel"], point["pixel"]) < 2 for point in fit_points):
        raise ValueError("The held-out marker must be separate from fitting points.")
    matrix, fit_error = fit_plane_calibration(fit_points)
    predicted = project_point(matrix, *held_out["pixel"])
    validation = {"marker_id": holdout_id, "pixel": held_out["pixel"],
                  "expected_world_mm": held_out["world_mm"],
                  "predicted_world_mm": predicted,
                  "error_mm": round(math.dist(predicted, held_out["world_mm"]), 3),
                  "recorded_at": time.time()}
    return {"device_id": source["device_id"], "frame_size": source["frame_size"],
            "homography": matrix, "points": fit_points, "fit_max_error_mm": fit_error,
            "saved_at": time.time(), "validations": [validation], "speed_validations": [],
            "source_file": source["source_file"], "source_sha256": source["source_sha256"]}
