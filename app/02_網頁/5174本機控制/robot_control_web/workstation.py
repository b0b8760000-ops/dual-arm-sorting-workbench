"""A read-only, explicitly whitelisted view of saved workstation settings.

This describes saved files, not connected hardware or successful picking.  Do
not use storage writers, controller connections, or inferred calibration here.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Mapping

from .arm_registry import ArmProfile


PRODUCTS = ("eraser", "correction-tape")
LANES = ("L1", "L2", "L3", "L4")
AFFINE_FIELDS = ("a11", "a12", "tx", "a21", "a22", "ty")


def build_workstation_snapshot(
    project_root: Path, dynamic_config_file: Path, profiles: Mapping[str, ArmProfile],
) -> dict[str, Any]:
    """Read each source independently, preserving unknown values as JSON null.

    Missing or malformed sources are listed in ``errors`` without preventing
    unrelated sources from being shown.  Error text never includes raw file
    contents, and all returned data fields use an explicit allowlist.
    """
    dynamic_path = Path(dynamic_config_file).resolve()
    calibration_path = Path(project_root).resolve() / "overhead_measurement_calibrations.json"
    errors: list[dict[str, str]] = []

    def problem(source: Path, message: str) -> None:
        errors.append({"source": str(source), "message": message})

    def read_object(path: Path) -> dict | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            problem(path, "Source file is missing.")
            return None
        except (OSError, UnicodeError, ValueError):
            problem(path, "Source file cannot be read as valid JSON.")
            return None
        if not isinstance(value, dict):
            problem(path, "Source must contain a JSON object.")
            return None
        return value

    def scalar(value: Any, kind: str, path: Path, field: str) -> Any:
        if value is None:
            return None
        if kind == "number":
            try:
                valid = type(value) in (int, float) and math.isfinite(value)
            except OverflowError:
                valid = False
        elif kind == "integer":
            valid = type(value) is int and value >= 0
        elif kind == "positive_integer":
            valid = type(value) is int and value > 0
        elif kind == "boolean":
            valid = type(value) is bool
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if valid:
            return value
        problem(path, f"{field} has an invalid {kind} value.")
        return None

    def object_value(value: Any, path: Path, field: str) -> dict:
        if isinstance(value, dict):
            return value
        if value is not None:
            problem(path, f"{field} must be a JSON object.")
        return {}

    def array_value(value: Any, path: Path, field: str) -> list:
        if isinstance(value, list):
            return value
        if value is not None:
            problem(path, f"{field} must be a JSON array.")
        return []

    def numbers(value: dict, fields: tuple[str, ...], path: Path, prefix: str) -> dict:
        return {field: scalar(value.get(field), "number", path, f"{prefix}.{field}") for field in fields}

    dynamic = read_object(dynamic_path) or {}
    camera = object_value(dynamic.get("camera"), dynamic_path, "camera")
    timing = object_value(dynamic.get("timing"), dynamic_path, "timing")
    belt = object_value(dynamic.get("belt"), dynamic_path, "belt")
    dynamic_arms = object_value(dynamic.get("arms"), dynamic_path, "arms")

    lanes = []
    for index, value in enumerate(array_value(dynamic.get("lanes"), dynamic_path, "lanes")):
        row = object_value(value, dynamic_path, f"lanes[{index}]")
        if row.get("id") not in LANES or row.get("arm") not in ("right", "left"):
            problem(dynamic_path, f"lanes[{index}] has an invalid lane or arm identifier.")
            continue
        lanes.append({"id": row["id"], "arm": row["arm"],
                      **numbers(row, ("y_min_mm", "y_max_mm"), dynamic_path, f"lanes[{index}]")})

    calibrations = read_object(calibration_path) or {}
    devices = object_value(calibrations.get("devices"), calibration_path, "devices")
    cameras = []
    for device_id, value in devices.items():
        row = object_value(value, calibration_path, "devices record")
        if not row:
            continue
        frame_size = row.get("frame_size")
        if not (isinstance(frame_size, list) and len(frame_size) == 2
                and all(type(size) is int and size > 0 for size in frame_size)):
            if frame_size is not None:
                problem(calibration_path, "Camera frame_size must contain two positive integers.")
            frame_size = None
        validations = []
        for validation in array_value(row.get("validations"), calibration_path, "validations"):
            if not isinstance(validation, dict):
                problem(calibration_path, "Camera validation must be a JSON object.")
                continue
            geometry = {field: scalar(validation[field], kind, calibration_path, f"validations.{field}")
                        for field, kind in (("error_mm", "number"), ("mean_error_mm", "number"),
                                            ("max_error_mm", "number"), ("point_count", "integer"))
                        if field in validation}
            validations.append(geometry)
        points = row.get("points")
        if points is not None and not isinstance(points, list):
            problem(calibration_path, "Camera points must be a JSON array.")
        cameras.append({"device_id": device_id, "frame_size": frame_size,
                        "fit_max_error_mm": scalar(row.get("fit_max_error_mm"), "number", calibration_path,
                                                   "fit_max_error_mm"),
                        "point_count": len(points) if isinstance(points, list) else None,
                        "validations": validations})

    arms = {}
    for arm_id in ("right", "left"):
        value = object_value(dynamic_arms.get(arm_id), dynamic_path, f"arms.{arm_id}")
        lane_values = object_value(value.get("lanes"), dynamic_path, f"arms.{arm_id}.lanes")
        boxes = object_value(value.get("ng_boxes"), dynamic_path, f"arms.{arm_id}.ng_boxes")
        heights = object_value(value.get("heights_above_belt_mm"), dynamic_path,
                               f"arms.{arm_id}.heights_above_belt_mm")
        pick_heights = object_value(heights.get("pick"), dynamic_path, f"arms.{arm_id}.heights.pick")
        profile = profiles.get(arm_id)
        source_files: dict[str, str | None] = {"teaching_model": None, "manual_boxes": None}
        teaching_model = None
        manual_poses = []
        if profile is not None:
            model_path = profile.source_file("world_to_robot_affine.json").resolve()
            boxes_path = profile.source_file("box_poses.json").resolve()
            source_files = {"teaching_model": str(model_path), "manual_boxes": str(boxes_path)}
            model = read_object(model_path)
            if model is not None:
                coefficients = numbers(model, AFFINE_FIELDS, model_path, "teaching_model")
                if all(number is not None for number in coefficients.values()):
                    teaching_model = {
                        **coefficients,
                        "ok": scalar(model.get("ok"), "boolean", model_path, "ok"),
                        **numbers(model, ("mean_error_mm", "max_error_mm"), model_path, "teaching_model"),
                        "point_count": scalar(model.get("point_count"), "integer", model_path, "point_count"),
                    }
                else:
                    problem(model_path, "Teaching model has missing or invalid affine coefficients.")
            manual = read_object(boxes_path)
            if manual is not None:
                for index, pose in enumerate(array_value(manual.get("poses"), boxes_path, "poses")):
                    if not isinstance(pose, dict):
                        problem(boxes_path, f"poses[{index}] must be a JSON object.")
                        continue
                    cartesian = object_value(pose.get("cartesian"), boxes_path, "cartesian")
                    joints = object_value(pose.get("joints"), boxes_path, "joints")
                    manual_poses.append({
                        "grid_id": scalar(pose.get("grid_id"), "string", boxes_path, "grid_id"),
                        "cartesian": numbers(cartesian, ("x", "y", "z", "a", "b", "c"), boxes_path, "cartesian"),
                        "joints": numbers(joints, tuple(f"J{i}" for i in range(1, 7)), boxes_path, "joints"),
                        "recorded_at_utc": scalar(pose.get("recorded_at_utc"), "string", boxes_path, "recorded_at_utc"),
                    })
        else:
            problem(Path(project_root).resolve(), f"No {arm_id} arm profile is configured.")
        arms[arm_id] = {
            "enabled": scalar(value.get("enabled"), "boolean", dynamic_path, f"arms.{arm_id}.enabled"),
            "port": scalar(value.get("port"), "string", dynamic_path, f"arms.{arm_id}.port"),
            "pick_x_mm": scalar(value.get("pick_x_mm"), "number", dynamic_path, f"arms.{arm_id}.pick_x_mm"),
            "lanes": {name: numbers(object_value(lane_values[name], dynamic_path, f"arms.{arm_id}.lanes.{name}"),
                                    ("x", "y", "belt_z", "world_y"), dynamic_path, f"arms.{arm_id}.lanes.{name}")
                      for name in LANES if name in lane_values},
            "ng_boxes": {product: numbers(object_value(boxes[product], dynamic_path, f"arms.{arm_id}.ng_boxes.{product}"),
                                          ("x", "y"), dynamic_path, f"arms.{arm_id}.ng_boxes.{product}")
                         for product in PRODUCTS if product in boxes},
            "heights_above_belt_mm": {
                **numbers(heights, ("hover", "safe", "release"), dynamic_path, f"arms.{arm_id}.heights"),
                "pick": numbers(pick_heights, PRODUCTS, dynamic_path, f"arms.{arm_id}.heights.pick"),
            },
            "teaching_model": teaching_model, "source_files": source_files, "manual_box_poses": manual_poses,
            **{flag: scalar(value.get(flag), "boolean", dynamic_path, f"arms.{arm_id}.{flag}")
               for flag in ("stage1_dry_verified", "align_to_item", "follow_belt", "continuous_path")},
        }

    return {
        "read_only": True, "read_at_utc": datetime.now(timezone.utc).isoformat(), "errors": errors,
        "sources": {"dynamic_config": str(dynamic_path), "calibrations": str(calibration_path)},
        "lanes": lanes, "cameras": cameras,
        "camera": {field: scalar(camera.get(field), kind, dynamic_path, f"camera.{field}")
                   for field, kind in (("device_id", "string"), ("index", "integer"),
                                       ("width", "positive_integer"), ("height", "positive_integer"))},
        "timing": {"belt_speed_mm_s": scalar(belt.get("speed_mm_s"), "number", dynamic_path, "belt.speed_mm_s"),
                   **numbers(timing, ("lead_time_s", "lateral_move_s"), dynamic_path, "timing")},
        "arms": arms,
        "capabilities": {"three_camera_correction": False, "visual_pickup_verification": False,
                         "dynamic_pick_point_selection": False, "left_transform_inference": False},
    }
