"""Local-only FastAPI boundary for the calibration and guarded motion services.

The application does not create a robot connection on import.  Its dependencies
are injectable so API tests can use fakes and an operator must deliberately
select/connect hardware in the service lifetime.
"""

from __future__ import annotations

from copy import deepcopy
from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext
import asyncio
import base64
import csv
import hmac
import hashlib
import inspect
import io
import json
import logging
import math
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from .contracts import AxisMapping, JointLimit, validate_joint_pose, validate_speed
from .camera_open_validator import CameraOpenValidator, CameraValidationError, NoopCameraOpenValidator
from .camera_profile import CameraProfileStore
from .camera_sources import DirectShowCameraCatalog
from .camera_window_manager import CameraWindowManager
from .hardware import HardwareBusyError, HardwareManager
from .initialization import InitializationSafetyError, InitializationService
from .motion import MotionLockedError, MotionService, MotionValidationError, controller_command_guard
from .arm_registry import ARM_IDS, ArmProfile, arm_profiles
from . import arm_operating_settings
from .workstation import build_workstation_snapshot
from .studio import StudioService, register_studio_routes
from .camera_tool import camera_tool_payload
from .cloud_outbox import read_outbox_status
from .left_pick_setup import left_pick_setup_defaults, preview_left_pick, validate_port, apply_left_pick
from . import motion_timing
from .dynamic_pick_runner import DynamicPickRunner
from .retained_arm_run import RetainedArmProcess, left_lead_offset, left_lead_total
from .right_pair import PAIR_DRY_RUN_REQUIRED, OFFSET_FILE, l4_offset, WINDOW_FILE, pair_window, save_review, reviewed_products, RightPair, fingerprint as pair_fingerprint, pair_status
from .device_key_store import DeviceKeyStore
from .overhead_measurement import (OverheadCalibrationStore, SingleObjectTracker,
                                   detect_foreground_candidates, fit_plane_calibration,
                                   project_point, world_measurement)
from .overhead_marker_import import read_marker_source, build_calibration_from_markers
from .overhead_models import OverheadModelCatalog, MAX_MODEL_BYTES
from .overhead_speed_pass import summarize_speed_pass
from .overhead_window_manager import OverheadWindowManager
from .profile_store import ProfileStore
from .planning_tasks import create_planning_router
from .model_comparison import ComparisonRecorder, ComparisonCommandMiddleware, create_comparison_router
from right_arm_cartesian_jog import is_idle_state
from right_arm_world_approach_test import format_absolute_move

LOCAL_VITE_ORIGIN = "http://127.0.0.1:5174"
logger = logging.getLogger(__name__)
RIGHT_CARTESIAN_LIMITS = {
    "x": (80.0, 280.0),
    "y": (-190.0, 180.0),
    "z": (30.0, 260.0),
}
TEMP_ARM_TEACHING_Z_TOLERANCE_MM = 2.0
TEMP_ARM_ORIENTATION_TOLERANCE_DEG = 0.5
CAMERA_STREAM_INTERVAL_SECONDS = 0.05


def _default_camera_factory(index: int):
    import cv2
    return cv2.VideoCapture(index, cv2.CAP_DSHOW)


def _default_ports():
    from serial.tools import list_ports
    return list_ports.comports()


def _default_arm_factory(port: str):
    from wlkata_mirobot import WlkataMirobot

    return WlkataMirobot(portname=port, debug=True)


def _encode_jpeg(frame: object) -> bytes | None:
    """Encode a camera frame only when a local stream is actively consuming it."""
    import cv2

    ok, encoded = cv2.imencode(".jpg", frame)
    return bytes(encoded) if ok else None


def _as_object(value: object, label: str = "request body") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(422, f"{label} must be a JSON object.")
    return value


async def _json_object(request: Request) -> dict[str, Any]:
    """Normalize malformed JSON and scalar/array bodies into one 422 contract."""
    try:
        return _as_object(await request.json())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "request body must be valid JSON object.")


def _required_string(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(422, f"{key} is required.")
    return value


def _profile_from_store(store: ProfileStore, workcell: str, arm: str, revision: str) -> dict[str, Any]:
    profile = store.read_revision(workcell, arm, revision)
    metadata = store.revision_metadata(workcell, arm, revision)
    profile.update({"workstation_id": workcell, "arm_id": arm, "revision": {"id": revision, "status": metadata["status"]}})
    safety = profile.get("safety_settings")
    if "joint_pose_command_verified" not in profile and isinstance(safety, Mapping):
        profile["joint_pose_command_verified"] = safety.get("joint_pose_command_verified", False)
    return profile


def _active_profile(store: ProfileStore, workcell: str, arm: str, revision: str | None = None) -> dict[str, Any]:
    if revision is None:
        revision = store.arm_metadata(workcell, arm).get("active_revision")
    if not isinstance(revision, str):
        raise MotionLockedError("No validated active revision is selected for this arm.")
    return _profile_from_store(store, workcell, arm, revision)


def _derived_draft(store: ProfileStore, payload: Mapping[str, Any], arm: str, update) -> str:
    """Copy a revision before recording a new measurement; never edit it in place."""
    workcell = _required_string(payload, "workstation_id")
    source_revision = _required_string(payload, "revision")
    profile = deepcopy(store.read_revision(workcell, arm, source_revision))
    update(profile)
    return store.create_revision(workcell, arm, profile, payload.get("new_revision"))


def _error(error: Exception) -> HTTPException:
    if isinstance(error, HTTPException):
        return error
    message = str(error)
    if isinstance(error, HardwareBusyError):
        return HTTPException(409, message)
    if isinstance(error, InitializationSafetyError):
        return HTTPException(423, message)
    if isinstance(error, MotionLockedError) and ("Idle" in message or "already active" in message or "motion is active" in message):
        return HTTPException(409, message)
    if isinstance(error, MotionLockedError):
        return HTTPException(423, str(error))
    if isinstance(error, RuntimeError):
        return HTTPException(409, str(error))
    if isinstance(error, (ValueError, KeyError, MotionValidationError)):
        return HTTPException(422, str(error))
    return HTTPException(409, str(error))


def _finite_number(value: object, label: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def _bounded_number(value: object, label: str, bounds: tuple[float, float]) -> float:
    number = _finite_number(value, label)
    minimum, maximum = bounds
    if not minimum <= number <= maximum:
        raise ValueError(f"{label} must be between {minimum:g} and {maximum:g}.")
    return number


def _normalize_world_affine_model(source: Mapping[str, Any]) -> dict[str, Any]:
    formula = source.get("formula")
    if isinstance(formula, Mapping):
        robot_x = formula.get("robot_x_mm")
        robot_y = formula.get("robot_y_mm")
        if isinstance(robot_x, Mapping) and isinstance(robot_y, Mapping):
            model = {
                "a11": _finite_number(robot_x.get("world_x_coefficient"), "robot_x world_x_coefficient"),
                "a12": _finite_number(robot_x.get("world_y_coefficient"), "robot_x world_y_coefficient"),
                "tx": _finite_number(robot_x.get("constant"), "robot_x constant"),
                "a21": _finite_number(robot_y.get("world_x_coefficient"), "robot_y world_x_coefficient"),
                "a22": _finite_number(robot_y.get("world_y_coefficient"), "robot_y world_y_coefficient"),
                "ty": _finite_number(robot_y.get("constant"), "robot_y constant"),
            }
        else:
            raise ValueError("formula must contain robot_x_mm and robot_y_mm mappings.")
    else:
        model = {
            "a11": _finite_number(source.get("a11"), "a11"),
            "a12": _finite_number(source.get("a12"), "a12"),
            "tx": _finite_number(source.get("tx"), "tx"),
            "a21": _finite_number(source.get("a21"), "a21"),
            "a22": _finite_number(source.get("a22"), "a22"),
            "ty": _finite_number(source.get("ty"), "ty"),
        }
    model.update({
        "ok": True,
        "model_type": source.get("model_type", "affine_world_xy_to_right_robot_cartesian_xy"),
        "point_count": len(source.get("selected_point_ids", [])) if isinstance(source.get("selected_point_ids"), list) else source.get("point_count"),
        "mean_error_mm": source.get("mean_residual_mm", source.get("mean_error_mm")),
        "max_error_mm": source.get("max_residual_mm", source.get("max_error_mm")),
        "selected_point_ids": source.get("selected_point_ids", []),
        "source": "existing_right_arm_world_to_robot_affine",
    })
    return model


def _normalized_teaching_points(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read both imported and web-recorded teaching records without inventing data."""
    raw = profile.get("teaching_points", [])
    if isinstance(raw, Mapping):
        raw = raw.get("points", [])
    if not isinstance(raw, list):
        raise ValueError("teaching_points must be a list or an object containing points.")
    result = []
    seen = set()
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise ValueError("Every teaching point needs a non-empty id.")
        point_id = item["id"].strip()
        if point_id in seen:
            raise ValueError(f"Duplicate teaching point id: {point_id}")
        seen.add(point_id)
        cartesian = item.get("cartesian") if isinstance(item.get("cartesian"), Mapping) else item
        world_x = item.get("world_x_mm", item.get("conveyor_x_mm"))
        world_y = item.get("world_y_mm", item.get("conveyor_y_mm"))
        raw_x = cartesian.get("x", cartesian.get("robot_x_mm"))
        raw_y = cartesian.get("y", cartesian.get("robot_y_mm"))
        raw_z = cartesian.get("z", cartesian.get("robot_z_mm"))
        normalized = {"id": point_id, "fit_usable": False}
        try:
            normalized.update({
                "world_x_mm": _finite_number(world_x, f"Teaching point {point_id} world X"),
                "world_y_mm": _finite_number(world_y, f"Teaching point {point_id} world Y"),
                "raw_cartesian": {
                    "x": _finite_number(raw_x, f"Teaching point {point_id} raw X"),
                    "y": _finite_number(raw_y, f"Teaching point {point_id} raw Y"),
                    "z": _finite_number(raw_z, f"Teaching point {point_id} raw Z"),
                    "a": _finite_number(cartesian.get("a", cartesian.get("robot_a_deg", 0)), f"Teaching point {point_id} raw A"),
                    "b": _finite_number(cartesian.get("b", cartesian.get("robot_b_deg", 0)), f"Teaching point {point_id} raw B"),
                    "c": _finite_number(cartesian.get("c", cartesian.get("robot_c_deg", 0)), f"Teaching point {point_id} raw C"),
                },
            })
            normalized["fit_usable"] = True
        except ValueError:
            # Read-only list still exposes the ID, but explicitly says that an
            # incomplete record cannot enter a transform fit.
            pass
        result.append(normalized)
    return result


def _finite_numeric(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _affine_like_recorded(value: object) -> bool:
    """Accept only finite 2D affine records; labels and non-empty dicts are not evidence."""
    if not isinstance(value, Mapping):
        return False
    formula = value.get("formula")
    if isinstance(formula, Mapping):
        expected = ("world_x_coefficient", "world_y_coefficient", "constant")
        return all(isinstance(formula.get(axis), Mapping)
                   and all(_finite_numeric(formula[axis].get(key)) for key in expected)
                   for axis in ("robot_x_mm", "robot_y_mm"))
    for key in ("matrix", "affine_matrix", "transform_matrix"):
        matrix = value.get(key)
        if (isinstance(matrix, (list, tuple)) and len(matrix) in {2, 3}
                and all(isinstance(row, (list, tuple)) and len(row) == 3
                        and all(_finite_numeric(item) for item in row) for row in matrix)):
            return True
    return False


def _camera_calibration_recorded(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    matrix = value.get("pixel_to_world_homography")
    observations = value.get("observations")
    return (isinstance(matrix, (list, tuple)) and len(matrix) == 3
            and all(isinstance(row, (list, tuple)) and len(row) == 3
                    and all(_finite_numeric(item) for item in row) for row in matrix)
            and isinstance(observations, Mapping) and bool(observations))


def _normalize_camera_observations(observations: Mapping[str, Any]):
    """Normalize web-entered pixel/world coordinate pairs."""
    from conveyor_camera_calibration import transform_pixel_to_world
    import cv2
    import numpy as np

    normalized: dict[str, Any] = {}
    explicit_pixels = []
    explicit_worlds = []
    for marker_id, raw in observations.items():
        point_id = str(marker_id)
        if not isinstance(raw, Mapping):
            raise ValueError(f"Observation {point_id} must include pixel and world coordinates.")
        pixel = raw.get("pixel")
        world = raw.get("world")
        if world is None and ("world_x_mm" in raw or "world_y_mm" in raw):
            world = [raw.get("world_x_mm"), raw.get("world_y_mm")]
        if not isinstance(pixel, (list, tuple)) or len(pixel) != 2:
            raise ValueError(f"Observation {point_id} pixel must be [u, v].")
        if not isinstance(world, (list, tuple)) or len(world) != 2:
            raise ValueError(f"Observation {point_id} world must be [x_mm, y_mm].")
        pixel_xy = (float(pixel[0]), float(pixel[1]))
        world_xy = (float(world[0]), float(world[1]))
        normalized[point_id] = {"pixel": [pixel_xy[0], pixel_xy[1]], "world_mm": [world_xy[0], world_xy[1]]}
        explicit_pixels.append(pixel_xy)
        explicit_worlds.append(world_xy)

    if len(explicit_pixels) < 4:
        raise ValueError("At least four marker observations are required.")
    pixels = np.asarray(explicit_pixels, dtype=np.float32).reshape(-1, 1, 2)
    worlds = np.asarray(explicit_worlds, dtype=np.float32).reshape(-1, 1, 2)
    method = cv2.RANSAC if len(explicit_pixels) >= 5 else 0
    homography, _ = cv2.findHomography(pixels, worlds, method)
    if homography is None:
        raise ValueError("Could not calculate a homography from these marker clicks.")
    errors = []
    for pixel_xy, world_xy in zip(explicit_pixels, explicit_worlds):
        predicted = np.asarray(transform_pixel_to_world(homography, pixel_xy))
        errors.append(float(np.linalg.norm(predicted - np.asarray(world_xy))))
    return homography, normalized, errors


def _finite_xy_mapping(value: object) -> bool:
    return isinstance(value, Mapping) and all(_finite_numeric(value.get(axis)) for axis in ("x", "y"))


def _complete_height_layer_evidence(layer: object) -> bool:
    """Check the immutable fit record shape before treating height flags as evidence."""
    if (not isinstance(layer, Mapping) or not isinstance(layer.get("id"), str) or not layer["id"].strip()
            or not _finite_numeric(layer.get("raw_z_mm")) or not _finite_numeric(layer.get("approach_z_mm"))):
        return False
    transform = layer.get("world_to_robot")
    if not _affine_like_recorded(transform) or not isinstance(transform, Mapping):
        return False
    fit = transform.get("fit")
    point_ids = fit.get("teaching_point_ids") if isinstance(fit, Mapping) else None
    residuals = fit.get("residuals_mm") if isinstance(fit, Mapping) else None
    if (not isinstance(point_ids, list) or not 4 <= len(point_ids) <= 6
            or not all(isinstance(point_id, str) and point_id.strip() for point_id in point_ids)
            or len(set(point_ids)) != len(point_ids) or not isinstance(residuals, Mapping)
            or set(residuals) != set(point_ids)
            or not all(_finite_numeric(error) and error >= 0 for error in residuals.values())
            or not _finite_numeric(fit.get("mean_residual_mm")) or fit["mean_residual_mm"] < 0
            or not _finite_numeric(fit.get("max_residual_mm")) or fit["max_residual_mm"] < 0):
        return False
    validation = layer.get("excluded_validation")
    if (not isinstance(validation, Mapping) or not isinstance(validation.get("point_id"), str)
            or validation["point_id"] in point_ids or not _finite_xy_mapping(validation.get("predicted_raw_xy_mm"))
            or not _finite_xy_mapping(validation.get("actual_raw_xy_mm"))
            or not _finite_numeric(validation.get("error_mm")) or validation["error_mm"] < 0):
        return False
    provenance = layer.get("fit_provenance")
    signature = provenance.get("signature") if isinstance(provenance, Mapping) else None
    return (isinstance(provenance, Mapping) and provenance.get("generator") == "server_height_fit_v1"
            and isinstance(signature, str) and len(signature) == 64
            and all(character in "0123456789abcdef" for character in signature.lower()))


def _profile_evidence_summary(profile: object) -> dict[str, Any]:
    """Summarize only recorded evidence; malformed sections fail closed."""
    source = profile if isinstance(profile, Mapping) else {}
    calibrations = source.get("camera_calibrations")
    camera_calibration_count = (sum(1 for item in calibrations.values() if _camera_calibration_recorded(item))
                                if isinstance(calibrations, Mapping) else 0)

    axis_mapping = source.get("axis_mapping")
    try:
        normalized_axes = AxisMapping(axis_mapping).axes if isinstance(axis_mapping, Mapping) else {}
        axis_mapping_recorded = (set(normalized_axes) == {"X", "Y", "Z"}
                                 and len({robot_axis for robot_axis, _sign in normalized_axes.values()}) == 3)
    except (TypeError, ValueError):
        axis_mapping_recorded = False

    xy_registration_recorded = _affine_like_recorded(source.get("world_to_robot"))

    layers = source.get("height_layers", [])
    layers_invalid = not isinstance(layers, list)
    recorded_layers: list[Mapping[str, Any]] = []
    if isinstance(layers, list):
        for layer in layers:
            if _complete_height_layer_evidence(layer):
                recorded_layers.append(layer)
            else:
                layers_invalid = True

    teaching = source.get("teaching_points", [])
    if isinstance(teaching, Mapping):
        teaching = teaching.get("points", [])
    teaching_invalid = not isinstance(teaching, list)
    teaching_ids: set[str] = set()
    teaching_point_count = 0
    if isinstance(teaching, list):
        for point in teaching:
            point_id = point.get("id") if isinstance(point, Mapping) else None
            if not isinstance(point_id, str) or not point_id.strip() or point_id in teaching_ids:
                teaching_invalid = True
                continue
            teaching_ids.add(point_id)
            teaching_point_count += 1

    if layers_invalid:
        recorded_layers = []
    if teaching_invalid:
        teaching_point_count = 0

    return {
        "camera_calibration_count": camera_calibration_count,
        "axis_mapping_recorded": axis_mapping_recorded,
        "xy_registration_recorded": xy_registration_recorded,
        "height_layers": {
            "recorded_count": len(recorded_layers),
            "measured_count": sum(layer.get("measured") is True for layer in recorded_layers),
            "validated_count": sum(layer.get("validated") is True for layer in recorded_layers),
            "invalid": layers_invalid,
        },
        "teaching_point_count": teaching_point_count,
        "teaching_points_invalid": teaching_invalid,
        "dynamic_pick": "locked",
    }


def _fit_height_transform(points: list[Mapping[str, Any]], validation: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fit one affine world-XY -> raw-XY transform and keep an excluded check."""
    import numpy as np

    world = np.asarray([[point["world_x_mm"], point["world_y_mm"]] for point in points], dtype=float)
    raw = np.asarray([[point["raw_cartesian"]["x"], point["raw_cartesian"]["y"]] for point in points], dtype=float)
    design = np.column_stack([world, np.ones(len(points))])
    if np.linalg.matrix_rank(design) < 3:
        raise ValueError("Selected teaching points are collinear; choose points spanning world X and Y.")
    coefficients, *_ = np.linalg.lstsq(design, raw, rcond=None)
    predicted = design @ coefficients
    residuals = np.linalg.norm(predicted - raw, axis=1)
    validation_design = np.asarray([validation["world_x_mm"], validation["world_y_mm"], 1.0], dtype=float)
    validation_predicted = validation_design @ coefficients
    validation_actual = validation["raw_cartesian"]
    validation_error = float(np.hypot(validation_predicted[0] - validation_actual["x"], validation_predicted[1] - validation_actual["y"]))
    model = {
        "model_type": "affine_world_xy_to_raw_cartesian_xy",
        "world_unit": "mm",
        "raw_xy_unit": "mm",
        "formula": {
            "robot_x_mm": {"world_x_coefficient": float(coefficients[0, 0]), "world_y_coefficient": float(coefficients[1, 0]), "constant": float(coefficients[2, 0])},
            "robot_y_mm": {"world_x_coefficient": float(coefficients[0, 1]), "world_y_coefficient": float(coefficients[1, 1]), "constant": float(coefficients[2, 1])},
        },
    }
    fit = {
        "teaching_point_ids": [point["id"] for point in points],
        "residuals_mm": {point["id"]: float(error) for point, error in zip(points, residuals)},
        "mean_residual_mm": float(np.mean(residuals)),
        "max_residual_mm": float(np.max(residuals)),
    }
    excluded = {"point_id": validation["id"], "predicted_raw_xy_mm": {"x": float(validation_predicted[0]), "y": float(validation_predicted[1])},
                "actual_raw_xy_mm": {"x": validation_actual["x"], "y": validation_actual["y"]}, "error_mm": validation_error}
    return {**model, "fit": fit}, excluded


def _evidence_bytes(layer_id: object, raw_z_mm: object, fit: object, validation: object) -> bytes:
    return json.dumps({"layer_id": layer_id, "raw_z_mm": raw_z_mm, "fit": fit, "validation": validation},
                      sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _signed_fit_evidence(secret: bytes, layer_id: object, raw_z_mm: object, fit: object, validation: object) -> str:
    return hmac.new(secret, _evidence_bytes(layer_id, raw_z_mm, fit, validation), hashlib.sha256).hexdigest()


def _load_fit_evidence_secret(root: Path) -> bytes:
    """Persist a local service-only signing key so browser-created JSON cannot forge fit evidence."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".height_fit_evidence_secret"
    try:
        secret = path.read_bytes()
    except FileNotFoundError:
        secret = secrets.token_bytes(32)
        temporary = root / ".height_fit_evidence_secret.tmp"
        temporary.write_bytes(secret)
        temporary.replace(path)
    if len(secret) < 32:
        raise RuntimeError("height-fit evidence secret is invalid")
    return secret


def _finite_mapping_values(value: object, keys: tuple[str, ...]) -> bool:
    return isinstance(value, Mapping) and all(key in value and isinstance(value[key], (int, float))
                                               and not isinstance(value[key], bool) and math.isfinite(value[key]) for key in keys)


def _review_profile(profile: Mapping[str, Any], evidence_secret: bytes) -> list[dict[str, Any]]:
    """Return explicit evidence checks without mutating a draft revision."""
    checks: list[dict[str, Any]] = []
    layers = profile.get("height_layers", [])
    if not isinstance(layers, list):
        return [{"code": "height_layers_invalid", "ok": False, "detail": "height_layers must be a list."}]
    if not layers:
        return [{"code": "height_layers_missing", "ok": False,
                 "detail": "At least one measured height layer and its excluded validation are required."}]
    for layer in layers:
        layer_id = layer.get("id") if isinstance(layer, Mapping) else None
        if not isinstance(layer, Mapping):
            checks.append({"code": "height_layer_invalid", "ok": False, "detail": "A height layer is not an object."})
            continue
        fit = layer.get("world_to_robot")
        fit_data = fit.get("fit") if isinstance(fit, Mapping) else None
        validation = layer.get("excluded_validation")
        provenance = layer.get("fit_provenance")
        ok = False
        try:
            layer_z = _finite_number(layer.get("raw_z_mm"), "height layer raw Z")
            formula = fit.get("formula") if isinstance(fit, Mapping) else None
            x_formula = formula.get("robot_x_mm") if isinstance(formula, Mapping) else None
            y_formula = formula.get("robot_y_mm") if isinstance(formula, Mapping) else None
            point_ids = fit_data.get("teaching_point_ids") if isinstance(fit_data, Mapping) else None
            residuals = fit_data.get("residuals_mm") if isinstance(fit_data, Mapping) else None
            structural = (layer.get("measured") is True and isinstance(point_ids, list) and 4 <= len(point_ids) <= 6
                          and all(isinstance(point_id, str) and point_id.strip() for point_id in point_ids)
                          and len(set(point_ids)) == len(point_ids) and isinstance(residuals, Mapping)
                          and set(residuals) == set(point_ids) and all(_finite_number(item, "fit residual") >= 0 for item in residuals.values())
                          and _finite_number(fit_data.get("mean_residual_mm"), "mean residual") >= 0
                          and _finite_number(fit_data.get("max_residual_mm"), "max residual") >= 0
                          and _finite_mapping_values(x_formula, ("world_x_coefficient", "world_y_coefficient", "constant"))
                          and _finite_mapping_values(y_formula, ("world_x_coefficient", "world_y_coefficient", "constant"))
                          and isinstance(validation, Mapping) and isinstance(validation.get("point_id"), str)
                          and validation["point_id"] not in point_ids and _finite_mapping_values(validation.get("predicted_raw_xy_mm"), ("x", "y"))
                          and _finite_mapping_values(validation.get("actual_raw_xy_mm"), ("x", "y"))
                          and _finite_number(validation.get("error_mm"), "excluded validation error") >= 0)
            expected_signature = _signed_fit_evidence(evidence_secret, layer_id, layer_z, fit, validation)
            signed = (isinstance(provenance, Mapping) and provenance.get("generator") == "server_height_fit_v1"
                      and isinstance(provenance.get("signature"), str)
                      and hmac.compare_digest(provenance["signature"], expected_signature))
            points = {point["id"]: point for point in _normalized_teaching_points(profile)}
            selected = [points[point_id] for point_id in point_ids]
            excluded = points[validation["point_id"]]
            measured = all(point["fit_usable"] and math.isclose(point["raw_cartesian"]["z"], layer_z, abs_tol=0.01)
                           for point in [*selected, excluded])
            expected_fit, expected_validation = _fit_height_transform(selected, excluded)
            reproduced = (_evidence_bytes(layer_id, layer_z, expected_fit, expected_validation)
                          == _evidence_bytes(layer_id, layer_z, fit, validation))
            ok = structural and signed and measured and reproduced
        except (KeyError, TypeError, ValueError):
            ok = False
        checks.append({"code": "height_layer_evidence", "layer_id": layer_id, "ok": ok,
                       "detail": "Measured affine fit plus one excluded validation point is required."})
    return checks


def create_app(
    *,
    store: ProfileStore | None = None,
    hardware: HardwareManager | None = None,
    initialization: InitializationService | None = None,
    motion: MotionService | None = None,
    frame_encoder: Callable[[object], bytes | None] | None = None,
    camera_catalog: DirectShowCameraCatalog | None = None,
    camera_window_manager: CameraWindowManager | None = None,
    overhead_window_manager: OverheadWindowManager | None = None,
    camera_open_validator: CameraOpenValidator | None = None,
    project_root: Path | None = None,
    planning_service=None,
    planning_service_factory=None,
    device_key_store: DeviceKeyStore | None = None,
    retain_arm_connection: bool | None = None,
) -> FastAPI:
    """Create a local API.  Supplied dependencies are intended for fake-backed tests."""
    data_root = Path(__file__).resolve().parent / "data"
    project_root = project_root or Path.cwd()
    store = store or ProfileStore(data_root, project_root=project_root)
    uses_injected_hardware = hardware is not None
    camera_catalog = camera_catalog or DirectShowCameraCatalog()
    camera_window_manager = camera_window_manager or CameraWindowManager()
    overhead_window_manager = overhead_window_manager or OverheadWindowManager()
    overhead_models = OverheadModelCatalog(project_root)
    camera_profile = CameraProfileStore(project_root)
    overhead_calibrations = OverheadCalibrationStore(project_root)
    overhead_backgrounds: dict[str, object] = {}
    overhead_trackers: dict[str, SingleObjectTracker] = {}
    overhead_speed_samples: dict[str, list[dict[str, float]]] = {}
    overhead_pass_summary_cache: dict[tuple, dict] = {}
    if camera_open_validator is None:
        can_validate_camera_open = (
            not uses_injected_hardware
            and callable(getattr(camera_catalog, "source", None))
            and callable(getattr(camera_catalog, "open", None))
        )
        camera_open_validator = (
            CameraOpenValidator(camera_catalog.source, lambda source: camera_catalog.open(source.camera_id))
            if can_validate_camera_open else NoopCameraOpenValidator()
        )
    hardware = hardware or HardwareManager(camera_catalog.open, _default_ports, arm_factory=_default_arm_factory)

    def connect_shared_arm(port: str):
        connect = getattr(hardware, "connect_arm", None)
        if not callable(connect):
            raise RuntimeError("hardware arm connection is not configured")
        arm = connect(port)
        comparison.attach_angle_arm(arm)
        return arm

    def release_right_hardware():
        if isinstance(hardware, HardwareManager):
            hardware.close(arm_id="right")
        else:
            hardware.close()  # Retain the existing single-arm adapter contract.

    def arm_handle(arm_id):
        if arm_id == "right":
            return hardware.arm
        return getattr(hardware, "arms", {}).get(arm_id)

    initialization = initialization or InitializationService(connect_shared_arm, release_arm=release_right_hardware)
    initialization_by_arm = {
        "right": initialization,
        "left": InitializationService(lambda port: hardware.connect_arm("left", port),
                                      release_arm=lambda: hardware.release_arm("left")),
    }
    motion = motion or MotionService(lambda _profile: hardware.arm)

    def arm_guard(arm_id):
        if arm_id == "right" or dynamic_runner.mode != "check":
            refuse_while_dynamic_running()
        return motion.controller_command_guard() if arm_id == "right" else controller_command_guard(arm_id)
    comparison = ComparisonRecorder(
        project_root / 'robot_control_web' / 'data' / 'model_comparisons',
        lambda: hardware.arm,
        lambda: initialization.status().get('initialized') is True,
        motion.controller_command_guard,
        model_factory=(lambda: planning_service) if planning_service is not None else planning_service_factory,
    )
    initialization.telemetry = comparison
    frame_encoder = frame_encoder or _encode_jpeg
    evidence_secret = _load_fit_evidence_secret(store.root)
    discovered_cameras: set[int] = set()
    frozen_frames: dict[str, dict[str, object]] = {}
    frozen_frame_ttl_seconds = 120
    dynamic_runner = DynamicPickRunner(motion_timing.dynamic_config_path(project_root).parent)
    if retain_arm_connection is True or (retain_arm_connection is None and not uses_injected_hardware):
        dynamic_runner.arm = RetainedArmProcess(dynamic_runner.folder, initialization_by_arm, arm_handle)
    device_keys = device_key_store or DeviceKeyStore(project_root / ".v3-private" / "disabled.key")

    def refuse_while_dynamic_running():
        if dynamic_runner.busy():
            raise HTTPException(409, "12 動態吸取正在使用手臂和鏡頭，請先到 12 頁按「停止」。")

    def camera_label(index: int) -> str:
        try:
            return camera_catalog.label(index)
        except ValueError:
            return f"Camera {index}"

    def camera_info(index: int, *, persist_seen: bool = False) -> dict[str, object]:
        source_lookup = getattr(camera_catalog, "source", None)
        if callable(source_lookup):
            try:
                return camera_profile.enrich(source_lookup(index), persist_seen=persist_seen)
            except ValueError:
                pass
        label = camera_label(index)
        return {"index": index, "label": label, "display_name": label, "raw_label": label}

    @asynccontextmanager
    async def lifespan(_app):
        yield
        try:
            dynamic_runner.stop()
        except Exception:
            logger.warning('Dynamic picking programs did not stop cleanly during shutdown.')
        try:
            comparison.close()
        except Exception:
            logger.warning('Comparison recorder did not finish cleanly during shutdown.')
        close = getattr(hardware, "close", None)
        if callable(close):
            try:
                close(force=bool(getattr(hardware, "faulted", False)))
            except MotionLockedError:
                # Releasing serial/camera handles while a motion owns the
                # shared dispatch lock would be less safe than retaining them.
                # A later explicit close can retry after motion stops.
                logger.warning("Shutdown left hardware handles intact because motion dispatch is still active.")
        close_camera_windows = getattr(camera_window_manager, "close_all", None)
        if callable(close_camera_windows):
            close_camera_windows()
        overhead_window_manager.close()

    app = FastAPI(title="Robot Control Web", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.v3_camera_open = lambda: overhead_window_manager.is_open() or camera_window_manager.is_open()
    app.state.v3_busy = lambda: dynamic_runner.busy() or timing_runner.running()
    app.include_router(create_planning_router(planning_service, service_factory=planning_service_factory))
    app.include_router(create_comparison_router(comparison))
    app.add_middleware(ComparisonCommandMiddleware, recorder=comparison)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[LOCAL_VITE_ORIGIN], allow_credentials=False,
        allow_methods=["GET", "POST"], allow_headers=["content-type"],
    )

    @app.get("/api/status")
    def status():
        camera_count = len(discovered_cameras)
        cameras = [camera_info(index) for index in sorted(discovered_cameras)]
        return {"camera_connected": hardware.camera is not None or camera_count > 0, "camera_count": camera_count,
                "cameras": cameras,
                "ports": list(getattr(hardware, "ports", [])),
                "arm_connected": hardware.arm is not None,
                "hardware_faulted": hardware.faulted, "motion_events": len(motion.audit_events),
                "initialization": initialization.status(),
                "dynamic_pick": "locked",
                "software_stop": {"available": True, "hardware_command_sent": False,
                                  "detail": "Software stop is not a physical emergency stop."}}

    @app.get("/api/logs")
    def audit_log(workstation_id: str, arm_id: str, limit: int = 50):
        if not 1 <= limit <= 100:
            raise HTTPException(422, "limit must be between 1 and 100.")
        events = [event for event in motion.audit_events if event.get("workstation") == workstation_id and event.get("arm") == arm_id]
        # Audit records intentionally contain only command targets and outcomes;
        # return a JSON copy so callers cannot mutate in-memory evidence.
        return {"workstation_id": workstation_id, "arm_id": arm_id, "events": json.loads(json.dumps(events[-limit:], allow_nan=False))}

    @app.post("/api/hardware/rescan")
    def rescan(_payload: dict[str, Any] = Depends(_json_object)):
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Close the overhead measurement window before rescanning cameras.")
        if getattr(camera_window_manager, "is_open", lambda: False)():
            raise HTTPException(409, "請先在 01 相機視窗按 S 儲存標點，再關閉該視窗，才能重新偵測鏡頭。")
        try:
            # Keep camera/serial teardown mutually exclusive with every motion
            # dispatch.  A scan itself sends no motion command.
            with motion.rescan_guard():
                camera_indices = camera_catalog.refresh()
                # Tests and integrators may supply an older, read-only
                # hardware adapter.  The production manager accepts the
                # named-device ids; retain that adapter contract elsewhere.
                supports_named_camera_ids = "camera_indices" in inspect.signature(hardware.rescan).parameters
                try:
                    result = (hardware.rescan(camera_indices=camera_indices) if supports_named_camera_ids
                              else hardware.rescan())
                except Exception:
                    for arm_id, controller in initialization_by_arm.items():
                        if arm_handle(arm_id) is None:
                            controller.reset()
                    raise
                for controller in initialization_by_arm.values():
                    controller.reset()
                discovered_cameras.clear()
                discovered_cameras.update(int(index) for index in result["cameras"])
                frozen_frames.clear()
                overhead_backgrounds.clear()
                overhead_trackers.clear()
                overhead_speed_samples.clear()
        except Exception as error:
            raise _error(error)
        persist_seen = _payload.get("persist_seen") is not False
        return {"cameras": [camera_info(int(index), persist_seen=persist_seen) for index in result["cameras"]], "ports": result["ports"]}

    @app.post("/api/camera-profile/name")
    async def update_camera_profile_name(request: Request):
        payload = await _json_object(request)
        try:
            return camera_profile.update_display_name(
                _required_string(payload, "device_id"),
                _required_string(payload, "display_name"),
            )
        except Exception as error:
            raise _error(error)

    @app.post("/api/camera-windows/open", status_code=201)
    async def open_camera_windows(request: Request):
        payload = await _json_object(request)
        camera_ids = payload.get("camera_ids")
        if not isinstance(camera_ids, list) or not camera_ids:
            raise HTTPException(422, "camera_ids must be a non-empty list.")
        try:
            normalized_ids = [int(camera_id) for camera_id in camera_ids]
        except (TypeError, ValueError):
            raise HTTPException(422, "camera_ids must contain camera index numbers.")
        if len(normalized_ids) > 4:
            raise HTTPException(422, "Open at most four camera windows at once.")
        if len(set(normalized_ids)) != len(normalized_ids):
            raise HTTPException(422, "camera_ids must not contain duplicates.")
        missing = [camera_id for camera_id in normalized_ids if camera_id not in discovered_cameras]
        if missing:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        labels = {camera_id: str(camera_info(camera_id)["label"]) for camera_id in normalized_ids}
        try:
            if overhead_window_manager.is_open():
                raise HTTPException(409, "Close the overhead measurement window before opening 01 camera windows.")
            validation = camera_open_validator.validate(normalized_ids)
            sources = {camera_id: camera_catalog.source(camera_id) for camera_id in normalized_ids}
            windows = camera_window_manager.open(
                normalized_ids,
                project_root=project_root,
                labels=labels,
                sources=sources,
            )
        except HTTPException:
            raise
        except CameraValidationError as error:
            return JSONResponse(status_code=409, content={"detail": error.code, "validation": error.report})
        except Exception as error:
            raise _error(error)
        return {"windows": windows, "validation": validation}

    @app.post("/api/camera-windows/close")
    async def close_camera_windows(request: Request):
        await _json_object(request)
        try:
            return camera_window_manager.close_all()
        except Exception as error:
            raise _error(error)

    @app.get("/api/workstations")
    def list_workstations():
        root = store.root / "workcell_profiles"
        return {"workstations": sorted(path.name for path in root.iterdir() if path.is_dir()) if root.is_dir() else []}

    @app.post("/api/workstations", status_code=201)
    async def create_workstation(request: Request):
        payload = await _json_object(request)
        workcell = _required_string(payload, "workstation_id")
        # Create only the directory; an arm/revision remains explicit.
        (store.root / "workcell_profiles" / workcell / "arms").mkdir(parents=True, exist_ok=True)
        return {"workstation_id": workcell}

    @app.get("/api/workstations/{workstation_id}/arms")
    def list_arms(workstation_id: str):
        path = store.root / "workcell_profiles" / workstation_id / "arms"
        if not path.is_dir():
            raise HTTPException(422, "Unknown workstation.")
        return {"arms": sorted(item.name for item in path.iterdir() if item.is_dir())}

    @app.get("/api/workstations/{workstation_id}/arms/{arm_id}/profile")
    def profile_summary(workstation_id: str, arm_id: str, revision: str | None = None):
        """Expose only local, non-secret limits needed to render a selected arm."""
        try:
            profile = _active_profile(store, workstation_id, arm_id, revision)
            limits = profile.get("joint_limits")
            if not isinstance(limits, Mapping):
                raise ValueError("Selected profile has no joint_limits mapping.")
            normalized = {name: list(values) for name, values in limits.items()
                          if isinstance(name, str) and isinstance(values, (list, tuple)) and len(values) == 2}
            if len(normalized) != 6:
                raise ValueError("Selected profile must define six joint limits.")
            safety = profile.get("safety_settings")
            if not isinstance(safety, Mapping):
                raise ValueError("Selected profile has no safety_settings mapping.")
            raw_xy = safety.get("raw_xy_envelope")
            raw_z = safety.get("raw_z_envelope")
            if not isinstance(raw_xy, Mapping) or not isinstance(raw_z, Mapping):
                raise ValueError("Selected profile must define raw Cartesian XY and Z envelopes.")
            safety_summary = {
                "raw_xy_envelope": {key: _finite_number(raw_xy.get(key), f"raw XY envelope {key}")
                                    for key in ("minimum_x_mm", "maximum_x_mm", "minimum_y_mm", "maximum_y_mm")},
                "raw_z_envelope": {key: _finite_number(raw_z.get(key), f"raw Z envelope {key}")
                                   for key in ("minimum_z_mm", "maximum_z_mm")},
                "minimum_speed": _finite_number(safety.get("minimum_speed"), "minimum speed"),
                "maximum_speed": _finite_number(safety.get("maximum_speed"), "maximum speed"),
                "travel_z_mm": _finite_number(safety.get("travel_z_mm"), "travel Z"),
            }
            evidence = _profile_evidence_summary(profile)
            return {"workstation_id": workstation_id, "arm_id": arm_id,
                    "revision": profile["revision"]["id"], "joint_limits": normalized,
                    "safety_limits": safety_summary, **evidence}
        except Exception as error:
            raise _error(error)

    @app.post("/api/workstations/{workstation_id}/arms", status_code=201)
    async def create_arm(workstation_id: str, request: Request):
        payload = await _json_object(request)
        arm = _required_string(payload, "arm_id")
        try:
            revision = store.create_revision(workstation_id, arm, payload.get("profile", {}), payload.get("revision"))
        except Exception as error:
            raise _error(error)
        return {"arm_id": arm, "revision": revision, "status": "draft"}

    @app.post("/api/arms/{arm_id}/revisions", status_code=201)
    async def create_revision(arm_id: str, request: Request):
        payload = await _json_object(request)
        workcell = _required_string(payload, "workstation_id")
        try:
            revision = store.create_revision(workcell, arm_id, _as_object(payload.get("profile", {}), "profile"), payload.get("revision"))
        except Exception as error:
            raise _error(error)
        return {"arm_id": arm_id, "revision": revision, "status": "draft"}

    @app.post("/api/arms/{arm_id}/activate-revision")
    async def activate_revision(arm_id: str, request: Request):
        payload = await _json_object(request)
        try:
            workcell = _required_string(payload, "workstation_id")
            revision = _required_string(payload, "revision")
            if store.revision_metadata(workcell, arm_id, revision).get("status") != "validated":
                raise ValueError("Only a validated revision can be activated.")
            profile = store.read_revision(workcell, arm_id, revision)
            checks = _review_profile(profile, evidence_secret)
            if not all(check["ok"] for check in checks):
                raise ValueError("Revision cannot activate until all recorded height-layer evidence passes review.")
            store.activate_revision(workcell, arm_id, revision)
        except Exception as error:
            raise _error(error)
        return {"active": True}

    @app.get("/api/arms/{arm_id}/revisions/{revision}/review")
    def review_revision(arm_id: str, revision: str, workstation_id: str):
        try:
            profile = store.read_revision(workstation_id, arm_id, revision)
            checks = _review_profile(profile, evidence_secret)
            return {"workstation_id": workstation_id, "arm_id": arm_id, "revision": revision,
                    "status": store.revision_metadata(workstation_id, arm_id, revision)["status"],
                    "ready_to_validate": all(check["ok"] for check in checks), "checks": checks}
        except Exception as error:
            raise _error(error)

    @app.post("/api/arms/{arm_id}/revisions/{revision}/validate", status_code=201)
    async def validate_revision(arm_id: str, revision: str, request: Request):
        payload = await _json_object(request)
        if payload.get("confirmed") is not True:
            raise HTTPException(423, "Revision validation requires confirmed: true.")
        try:
            workcell = _required_string(payload, "workstation_id")
            if store.revision_metadata(workcell, arm_id, revision).get("status") != "draft":
                raise ValueError("Only a draft revision can be validated into a new immutable revision.")
            source = store.read_revision(workcell, arm_id, revision)
            checks = _review_profile(source, evidence_secret)
            if not all(check["ok"] for check in checks):
                raise ValueError("Revision is missing required height-layer fit or excluded validation evidence.")
            profile = deepcopy(source)
            for layer in profile.get("height_layers", []):
                if isinstance(layer, dict) and layer.get("measured") is True:
                    layer["validated"] = True
            validated_revision = store.create_revision(workcell, arm_id, profile, payload.get("new_revision"))
            store.set_revision_status(workcell, arm_id, validated_revision, "validated")
            return {"workstation_id": workcell, "arm_id": arm_id, "source_revision": revision,
                    "revision": validated_revision, "status": "validated", "active": False, "checks": checks}
        except Exception as error:
            raise _error(error)

    def overhead_identity(camera_id: int, device_id: str):
        if camera_id not in discovered_cameras:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        info = camera_info(camera_id)
        if not info.get("device_id"):
            raise HTTPException(422, "This camera has no stable device identity.")
        if device_id != info["device_id"]:
            raise HTTPException(409, "Selected camera identity changed; select a camera again.")
        return info

    def overhead_calibration_fingerprint(record):
        if not record:
            return ""
        relevant = {"frame_size": record.get("frame_size"), "homography": record.get("homography")}
        return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode("utf-8")).hexdigest()

    @app.get("/api/overhead/cameras/{camera_id}/marker-records")
    def overhead_marker_records(camera_id: int, device_id: str):
        overhead_identity(camera_id, device_id)
        try:
            return read_marker_source(project_root, camera_id, device_id)
        except FileNotFoundError as error:
            raise HTTPException(404, str(error))
        except Exception as error:
            raise _error(error)

    @app.get("/api/quick/transfer")
    def transfer_status():
        return {**dynamic_runner.transfer.status(dynamic_runner),
                "right": dynamic_runner.right_transfer.status(dynamic_runner)}

    @app.post("/api/quick/transfer")
    def approve_transfer(payload: dict = Depends(_json_object)):
        refuse_while_dynamic_running()
        side = payload.get("side", "left")
        if side not in ("left", "right"):
            raise HTTPException(422, "請選擇手臂")
        check = dynamic_runner.right_transfer if side == "right" else dynamic_runner.transfer
        if "follow" in payload:
            if type(payload["follow"]) is not bool:
                raise HTTPException(422, "吸取模式無效")
            if timing_runner.running() or (dynamic_stop_task is not None and not dynamic_stop_task.done()):
                raise HTTPException(409, "請等待計時與運轉完全結束")
            check.choose(payload["follow"])
            return transfer_status()
        if check.follow and payload.get("verified_follow") is not True:
            raise HTTPException(409, "請從新版操作頁核對跟帶模式")
        if payload.get("revoke") is True:
            check.approved = False
            return transfer_status()
        if payload.get("confirmed") is not True or check.status(dynamic_runner)["missing"]:
            raise HTTPException(409, "請先完成所選手臂兩道、兩種產品含送盒返回的空跑並確認")
        check.approved = True
        return transfer_status()

    @app.post("/api/quick/camera/{camera_id}/preview")
    async def quick_preview(camera_id: int, request: Request):
        payload = await _json_object(request)
        device = _required_string(payload, "device_id")
        overhead_identity(camera_id, device)
        try:
            source = read_marker_source(project_root, camera_id, device)
            if source["source_sha256"] != payload.get("source_sha256"):
                raise ValueError("標點已變更，請重新讀取")
            record = build_calibration_from_markers(source, _required_string(payload, "holdout_id"))
            return record["validations"][0]
        except (ValueError, FileNotFoundError) as error:
            raise _error(error)

    @app.post("/api/overhead/cameras/{camera_id}/calibration/from-markers", status_code=201)
    async def overhead_import_markers(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Close the 08 measurement window before changing calibration.")
        try:
            source = read_marker_source(project_root, camera_id, device_id)
            if payload.get("source_sha256") != source["source_sha256"]:
                raise HTTPException(409, "01 marker file changed; load its points again in 02.")
            record = build_calibration_from_markers(source, _required_string(payload, "holdout_id"))
            refuse_while_dynamic_running()
            overhead_calibrations.put(device_id, record)
            return {"camera_id": camera_id, "device_id": device_id,
                    "frame_size": record["frame_size"], "fit_max_error_mm": record["fit_max_error_mm"],
                    "validation": record["validations"][0], "calibration_status": "validation_recorded"}
        except FileNotFoundError as error:
            raise HTTPException(404, str(error))
        except Exception as error:
            raise _error(error)

    def overhead_live_status(camera_id: int, device_id: str):
        raw = overhead_window_manager.status(camera_id=camera_id, device_id=device_id)
        reader = getattr(overhead_window_manager, "events", None)
        saved = reader(camera_id=camera_id, device_id=device_id) if callable(reader) else {}
        if (saved.get("device_id") not in (None, device_id) or
                (raw.get("session_id") and saved.get("session_id") != raw["session_id"])):
            saved = {}
        counts = raw.get("counts")
        session_id = raw.get("session_id")
        if counts is None:
            rows = saved.get("rows", [])
            counts = {"good": 0, "defect": 0, "total": len(rows)}
            for row in rows:
                name = str(row.get("class_name") or "unknown")
                counts[name] = counts.get(name, 0) + 1
                counts["defect" if row.get("defective") else "good"] += 1
            session_id = session_id or saved.get("session_id")
        frame_size = raw.get("frame_size")
        calibration = overhead_calibrations.get(device_id)
        calibration_status = ("camera_closed" if frame_size is None else
                              "uncalibrated" if calibration is None else
                              "resolution_mismatch" if calibration.get("frame_size") != frame_size else
                              "validation_recorded" if calibration.get("validations") else "unvalidated")
        object_pixel = raw.get("object_pixel")
        result = {"pixel": object_pixel, "world": None} if object_pixel else None
        if result and calibration_status in ("unvalidated", "validation_recorded"):
            try:
                result["world"] = world_measurement(calibration["homography"], object_pixel)
            except ValueError:
                calibration_status = "projection_invalid"
        objects = []
        for pixel in raw.get("objects_pixel", []):
            entry = {"pixel": pixel, "world": None}
            if calibration_status in ("unvalidated", "validation_recorded"):
                try:
                    entry["world"] = world_measurement(calibration["homography"], pixel)
                except ValueError:
                    pass
            objects.append(entry)
        speeds, ys = [], []
        if calibration_status in ("unvalidated", "validation_recorded"):
            for row in raw.get("recent_candidates", []):
                try:
                    world = world_measurement(calibration["homography"], row["pixel"])
                    if world["velocity_mm_s"]:
                        speeds.append(world["velocity_mm_s"]["speed"])
                        ys.append(world["y_mm"])
                except (KeyError, TypeError, ValueError):
                    continue
        speed_passes = []
        for pass_record in saved.get("speed_passes", [])[-5:]:
            if not isinstance(pass_record, dict):
                continue
            reason = ("uncalibrated" if not calibration else
                      "resolution_mismatch" if calibration.get("frame_size") != saved.get("frame_size") else
                      "calibration_changed" if saved.get("calibration_fingerprint") !=
                      overhead_calibration_fingerprint(calibration) else None)
            if reason:
                summary = {"track_id": pass_record.get("track_id"),
                           "class_name": pass_record.get("class_name"),
                           "started_at_utc": pass_record.get("started_at_utc"),
                           "frame_count": len(pass_record.get("samples") or []),
                           "status": "unusable", "reason": reason}
            else:
                samples = pass_record.get("samples")
                samples = samples if isinstance(samples, list) else []
                last_sequence = samples[-1][0] if samples and isinstance(samples[-1], list) and samples[-1] else None
                cache_key = (device_id, saved.get("session_id"), pass_record.get("track_id"),
                             overhead_calibration_fingerprint(calibration), len(samples), last_sequence)
                summary = overhead_pass_summary_cache.get(cache_key)
                if summary is None:
                    summary = summarize_speed_pass(calibration["homography"], pass_record)
                    overhead_pass_summary_cache[cache_key] = summary
                    if len(overhead_pass_summary_cache) > 25:
                        overhead_pass_summary_cache.pop(next(iter(overhead_pass_summary_cache)))
                summary = dict(summary)
            summary.update({"pass_id": f'{saved.get("session_id")}:{pass_record.get("track_id")}',
                            "session_id": saved.get("session_id"), "model_id": saved.get("model_id")})
            speed_passes.append(summary)
        return {"camera_id": camera_id, "device_id": device_id,
                "session_id": session_id,
                "status": raw.get("status", "closed"), "frame_size": frame_size,
                "captured_at_monotonic": raw.get("captured_at_monotonic"),
                "frame_sequence": raw.get("frame_sequence"),
                "background_ready": bool(raw.get("background_ready")),
                "candidate_count": raw.get("candidate_count", 0),
                "unmatched_defect_count": raw.get("unmatched_defect_count", 0),
                "inference_ms": raw.get("inference_ms"), "counts": counts,
                "objects": objects, "detail": raw.get("detail", ""),
                "object": result, "recent_speed_samples": speeds, "recent_y_samples": ys,
                "speed_passes": speed_passes,
                "calibration_status": calibration_status,
                "last_validation": calibration["validations"][-1] if calibration and calibration.get("validations") else None,
                "last_speed_validation": calibration["speed_validations"][-1] if calibration and calibration.get("speed_validations") else None}

    @app.post("/api/overhead/window/open", status_code=201)
    async def open_overhead_window(request: Request):
        payload = await _json_object(request)
        try:
            camera_id = int(payload.get("camera_id", -1))
        except (TypeError, ValueError):
            raise HTTPException(422, "camera_id must be a camera index number.")
        device_id = _required_string(payload, "device_id")
        info = overhead_identity(camera_id, device_id)
        try:
            model = overhead_models.get(str(payload.get("model_id") or "best_9"))
            if not model["mapping_ready"]:
                raise ValueError("Assign each model class a role before opening 08.")
        except Exception as error:
            raise _error(error)
        if callable(getattr(camera_window_manager, "is_open", None)) and camera_window_manager.is_open():
            raise HTTPException(409, "Close the 01 camera window before opening the overhead camera.")
        refuse_while_dynamic_running()
        try:
            source = camera_catalog.source(camera_id)
            return overhead_window_manager.open(camera_id=camera_id, device_id=device_id,
                device_path=source.device_path, label=str(info["display_name"]), project_root=project_root,
                model_path=model["path"], class_mapping=model["mapping"], model_id=model["id"],
                calibration_fingerprint=overhead_calibration_fingerprint(overhead_calibrations.get(device_id)))
        except Exception as error:
            raise _error(error)

    @app.get("/api/overhead/models")
    def list_overhead_models():
        try:
            return {"models": overhead_models.list_models()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/overhead/models/upload", status_code=201)
    async def upload_overhead_model(request: Request, filename: str):
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Close the 08 window before uploading another model.")
        if not filename.lower().endswith(".pt"):
            raise HTTPException(422, "Choose an Ultralytics .pt model file.")
        overhead_models.upload_root.mkdir(parents=True, exist_ok=True)
        temporary = overhead_models.upload_root / f".incoming-{uuid4().hex}.pt"
        size = 0
        try:
            with temporary.open("wb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_MODEL_BYTES:
                        raise HTTPException(413, "Model exceeds the 250 MB upload limit.")
                    output.write(chunk)
            return {"model": {key: value for key, value in
                    overhead_models.register_temp(temporary, filename).items() if key != "path"}}
        except Exception as error:
            raise _error(error)
        finally:
            temporary.unlink(missing_ok=True)

    @app.post("/api/overhead/models/{model_id}/mapping")
    async def set_overhead_model_mapping(model_id: str, request: Request):
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Close the 08 window before changing model class roles.")
        payload = await _json_object(request)
        try:
            model = overhead_models.set_mapping(model_id, payload.get("mapping"))
            return {"model": {key: value for key, value in model.items() if key != "path"}}
        except Exception as error:
            raise _error(error)

    @app.post("/api/overhead/window/close")
    async def close_overhead_window(request: Request):
        await _json_object(request)
        return overhead_window_manager.close()

    @app.post("/api/overhead/window/clear-records")
    async def clear_overhead_records(request: Request):
        await _json_object(request)
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Close the 08 window before clearing the current count and CSV.")
        try:
            return overhead_window_manager.clear_records()
        except Exception as error:
            raise _error(error)

    @app.post("/api/overhead/cameras/{camera_id}/speed-validation/clear")
    async def clear_overhead_speed_checks(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        try:
            calibration = overhead_calibrations.get(device_id)
            if not calibration:
                raise ValueError("No calibration exists for this camera.")
            calibration["speed_validations"] = []
            overhead_calibrations.put(device_id, calibration)
            return {"cleared": True, "device_id": device_id}
        except Exception as error:
            raise _error(error)

    @app.get("/api/overhead/window/status")
    def get_overhead_window_status(camera_id: int, device_id: str):
        overhead_identity(camera_id, device_id)
        return overhead_live_status(camera_id, device_id)

    @app.get("/api/overhead/cameras/{camera_id}/events.csv")
    def overhead_events_csv(camera_id: int, device_id: str):
        overhead_identity(camera_id, device_id)
        reader = getattr(overhead_window_manager, "events", None)
        payload = reader(camera_id=camera_id, device_id=device_id) if callable(reader) else {"rows": [], "session_id": None}
        calibration = overhead_calibrations.get(device_id)
        calibrated = (calibration is not None and
                      calibration.get("frame_size") == payload.get("frame_size"))
        output = io.StringIO()
        fields = ["session_id", "recorded_at_utc", "track_id", "class_name", "defective",
                  "confidence", "pixel_x", "pixel_y", "x_mm", "y_mm", "theta_deg",
                  "vx_mm_s", "vy_mm_s", "speed_mm_s", "calibration_status"]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in payload.get("rows", []):
            world = None
            if calibrated:
                try:
                    world = world_measurement(calibration["homography"], row)
                except (KeyError, TypeError, ValueError):
                    pass
            velocity = (world or {}).get("velocity_mm_s") or {}
            writer.writerow({
                "session_id": payload.get("session_id"), "recorded_at_utc": row.get("recorded_at_utc"),
                "track_id": row.get("track_id"), "class_name": row.get("class_name"),
                "defective": row.get("defective"), "confidence": row.get("confidence"),
                "pixel_x": row.get("pixel_x"), "pixel_y": row.get("pixel_y"),
                "x_mm": (world or {}).get("x_mm"), "y_mm": (world or {}).get("y_mm"),
                "theta_deg": (world or {}).get("theta_deg"), "vx_mm_s": velocity.get("x"),
                "vy_mm_s": velocity.get("y"), "speed_mm_s": velocity.get("speed"),
                "calibration_status": "calibrated" if world else "unavailable",
            })
        return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=overhead-recognition.csv"})

    def overhead_active_frame_size(camera_id: int, device_id: str):
        if overhead_window_manager.is_open():
            live = overhead_window_manager.status(camera_id=camera_id, device_id=device_id)
            if live.get("status") != "running" or not live.get("frame_size"):
                raise HTTPException(409, "Overhead window has no current frame yet.")
            return live["frame_size"]
        frame, _, _ = overhead_frame(camera_id)
        return overhead_size(frame)

    def overhead_frame(camera_id: int):
        try:
            with hardware.stream_camera(camera_id) as camera:
                reader = getattr(hardware, "read_stream_sample", None)
                if callable(reader):
                    ok, frame, captured_at, sequence = reader(camera_id, camera)
                else:
                    reader = getattr(hardware, "read_stream_frame", None)
                    ok, frame = reader(camera_id, camera) if callable(reader) else camera.read()
                    captured_at, sequence = time.monotonic(), time.monotonic_ns()
            if not ok or frame is None:
                raise RuntimeError("Camera did not provide a measurement frame.")
            return frame, captured_at, sequence
        except Exception as error:
            raise _error(error)

    def overhead_size(frame):
        return [int(frame.shape[1]), int(frame.shape[0])]

    @app.get("/api/overhead/cameras/{camera_id}/sample")
    def overhead_sample(camera_id: int, device_id: str):
        overhead_identity(camera_id, device_id)
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Use the native overhead window status while it owns the camera.")
        frame, captured_at, sequence = overhead_frame(camera_id)
        frame_size = overhead_size(frame)
        background = overhead_backgrounds.get(device_id)
        if background is not None and background.shape != frame.shape:
            overhead_backgrounds.pop(device_id, None)
            overhead_trackers.pop(device_id, None)
            overhead_speed_samples.pop(device_id, None)
            background = None
        candidates = detect_foreground_candidates(frame, background) if background is not None else []
        tracker = overhead_trackers.setdefault(device_id, SingleObjectTracker())
        candidate = tracker.update(candidates, captured_at, sequence)
        calibration = overhead_calibrations.get(device_id)
        status = ("uncalibrated" if calibration is None else
                  "resolution_mismatch" if calibration.get("frame_size") != frame_size else
                  "validation_recorded" if calibration.get("validations") else "unvalidated")
        result = None
        if candidate is not None:
            result = {"pixel": candidate, "world": None}
            if status in ("unvalidated", "validation_recorded"):
                try:
                    result["world"] = world_measurement(calibration["homography"], candidate)
                except ValueError:
                    status = "projection_invalid"
        speed = result["world"]["velocity_mm_s"] if result and result["world"] else None
        if speed is not None:
            history = overhead_speed_samples.setdefault(device_id, [])
            if not history or history[-1]["sequence"] != sequence:
                history.append({"sequence": sequence, "captured_at": captured_at,
                                "observed_at": time.monotonic(), "speed": speed["speed"]})
                del history[:-20]
        elif candidate is not None:
            history = overhead_speed_samples.get(device_id, [])
            if history and history[-1]["sequence"] != sequence:
                overhead_speed_samples.pop(device_id, None)
        elif candidate is None or status not in ("unvalidated", "validation_recorded"):
            overhead_speed_samples.pop(device_id, None)
        jpeg = frame_encoder(frame)
        if not jpeg:
            raise HTTPException(409, "Could not encode camera frame.")
        return {"camera_id": camera_id, "device_id": device_id, "frame_size": frame_size,
                "captured_at_monotonic": captured_at, "frame_sequence": sequence,
                "image_data_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"),
                "background_ready": background is not None,
                "candidate_count": len(candidates), "object": result,
                "calibration_status": status,
                "last_validation": calibration["validations"][-1] if calibration and calibration.get("validations") else None,
                "last_speed_validation": calibration["speed_validations"][-1] if calibration and calibration.get("speed_validations") else None}

    @app.post("/api/overhead/cameras/{camera_id}/background")
    async def overhead_background(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        if overhead_window_manager.is_open():
            raise HTTPException(409, "Press B in the native overhead window to record the empty belt.")
        if payload.get("empty_belt_confirmed") is not True:
            raise HTTPException(422, "Confirm the selected camera shows an empty belt.")
        frame, captured_at, _ = overhead_frame(camera_id)
        overhead_backgrounds[device_id] = frame.copy()
        overhead_trackers.pop(device_id, None)
        overhead_speed_samples.pop(device_id, None)
        return {"camera_id": camera_id, "device_id": device_id,
                "frame_size": overhead_size(frame), "captured_at_monotonic": captured_at,
                "background_ready": True}

    @app.get("/api/overhead/cameras/{camera_id}/calibration")
    def overhead_get_calibration(camera_id: int, device_id: str):
        overhead_identity(camera_id, device_id)
        return {"camera_id": camera_id, "device_id": device_id,
                "calibration": overhead_calibrations.get(device_id)}

    @app.post("/api/overhead/cameras/{camera_id}/calibration", status_code=201)
    async def overhead_save_calibration(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        frame_size = overhead_active_frame_size(camera_id, device_id)
        if payload.get("frame_size") != frame_size:
            raise HTTPException(409, "Camera resolution changed; capture calibration points again.")
        try:
            matrix, fit_error = fit_plane_calibration(payload.get("points"))
        except ValueError as error:
            raise _error(error)
        record = {"device_id": device_id, "frame_size": frame_size,
                  "homography": matrix, "points": payload["points"],
                  "fit_max_error_mm": fit_error, "saved_at": time.time(), "validations": [],
                  "speed_validations": []}
        overhead_calibrations.put(device_id, record)
        overhead_trackers.pop(device_id, None)
        overhead_speed_samples.pop(device_id, None)
        return {"camera_id": camera_id, "device_id": device_id,
                "calibration_status": "unvalidated", "fit_max_error_mm": fit_error,
                "frame_size": frame_size}

    @app.post("/api/overhead/cameras/{camera_id}/validation")
    async def overhead_validate(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        calibration = overhead_calibrations.get(device_id)
        if not calibration:
            raise HTTPException(422, "Calibrate this camera before independent validation.")
        frame_size = overhead_active_frame_size(camera_id, device_id)
        if calibration.get("frame_size") != frame_size or payload.get("frame_size") != frame_size:
            raise HTTPException(409, "Camera resolution changed; calibration is not applicable.")
        try:
            pixel = payload["pixel"]
            expected = payload["expected_world_mm"]
            if (len(pixel) != 2 or len(expected) != 2 or
                    not all(isinstance(value, (int, float)) and math.isfinite(value) for value in [*pixel, *expected])):
                raise ValueError("Validation coordinates must be finite XY pairs.")
            if any(math.dist(pixel, point["pixel"]) < 2 for point in calibration["points"]):
                raise ValueError("Use a held-out point, separate from the four calibration points.")
            if not (0 <= pixel[0] < frame_size[0] and 0 <= pixel[1] < frame_size[1]):
                raise ValueError("Validation pixel is outside the camera frame.")
            predicted = project_point(calibration["homography"], *pixel)
            error_mm = round(math.dist(predicted, expected), 3)
        except (KeyError, TypeError, ValueError) as error:
            raise _error(error)
        result = {"pixel": pixel, "expected_world_mm": expected,
                  "predicted_world_mm": predicted, "error_mm": error_mm,
                  "recorded_at": time.time()}
        overhead_calibrations.add_validation(device_id, result)
        return {"camera_id": camera_id, "device_id": device_id, **result}

    @app.post("/api/overhead/cameras/{camera_id}/speed-validation")
    async def overhead_validate_speed(camera_id: int, request: Request):
        payload = await _json_object(request)
        device_id = _required_string(payload, "device_id")
        overhead_identity(camera_id, device_id)
        if "pass_id" in payload:
            pass_id = _required_string(payload, "pass_id")
            try:
                distance = _finite_number(payload.get("distance_mm"), "distance_mm")
                elapsed = _finite_number(payload.get("elapsed_s"), "elapsed_s")
            except ValueError as error:
                raise _error(error)
            if distance <= 0 or elapsed <= 0:
                raise HTTPException(422, "Distance and elapsed time must be positive.")
            reference = distance / elapsed
            if not math.isfinite(reference) or reference <= 0:
                raise HTTPException(422, "Distance divided by time is outside the usable range.")
            calibration = overhead_calibrations.get(device_id)
            if not calibration:
                raise HTTPException(422, "Calibrate this camera before speed validation.")
            available = overhead_live_status(camera_id, device_id)["speed_passes"]
            selected = next((row for row in available if row["pass_id"] == pass_id), None)
            if selected is None:
                raise HTTPException(422, "This pass is not in the selected camera session.")
            if selected["status"] != "ready":
                raise HTTPException(422, f'This pass cannot be validated: {selected["reason"]}.')
            if any(row.get("pass_id") == pass_id for row in calibration.get("speed_validations", [])):
                raise HTTPException(409, "This pass already has a speed comparison. Clear comparisons to retry.")
            measured = selected["speed_mm_s"]
            error = measured - reference
            error_percent = error / reference * 100
            if not math.isfinite(error_percent):
                raise HTTPException(422, "Reference speed is outside the usable comparison range.")
            result = {
                "pass_id": pass_id, "session_id": selected["session_id"],
                "track_id": selected["track_id"], "model_id": selected["model_id"],
                "distance_mm": distance, "elapsed_s": elapsed,
                "camera_speed_mm_s": measured,
                "vx_mm_s": selected["vx_mm_s"], "vy_mm_s": selected["vy_mm_s"],
                "speed_range_mm_s": selected["speed_range_mm_s"],
                "frame_count": selected["frame_count"],
                "speed_sample_count": selected["speed_sample_count"],
                "duration_s": selected["duration_s"],
                "calibration_fingerprint": overhead_calibration_fingerprint(calibration),
                "reference_speed_mm_s": round(reference, 2),
                "error_mm_s": round(error, 2),
                "absolute_error_mm_s": round(abs(error), 2),
                "error_percent": round(error_percent, 2),
                "recorded_at": time.time(),
            }
            overhead_calibrations.add_speed_validation(device_id, result)
            return {"camera_id": camera_id, "device_id": device_id, **result}
        try:
            reference = _finite_number(payload.get("reference_speed_mm_s"), "reference_speed_mm_s")
        except ValueError as error:
            raise _error(error)
        if reference <= 0:
            raise HTTPException(422, "reference_speed_mm_s must be positive.")
        calibration = overhead_calibrations.get(device_id)
        if not calibration:
            raise HTTPException(422, "Calibrate this camera before speed validation.")
        if overhead_window_manager.is_open():
            live = overhead_window_manager.status(camera_id=camera_id, device_id=device_id)
            if (live.get("status") != "running" or
                    live.get("frame_size") != calibration.get("frame_size") or
                    not live.get("object_pixel")):
                raise HTTPException(422, "A current, calibrated moving object is required.")
            speeds = []
            for row in live.get("recent_candidates", []):
                try:
                    world = world_measurement(calibration["homography"], row["pixel"])
                    speed = world["velocity_mm_s"]
                    if speed:
                        speeds.append(speed["speed"])
                except (KeyError, TypeError, ValueError):
                    continue
        else:
            history = overhead_speed_samples.get(device_id, [])
            speeds = [row["speed"] for row in history]
            if history and time.monotonic() - history[-1]["observed_at"] > 2:
                speeds = []
        if len(speeds) < 5:
            raise HTTPException(422, "At least five recent tracked speed samples are required.")
        mean = sum(speeds) / len(speeds)
        result = {"sample_count": len(speeds), "mean_speed_mm_s": round(mean, 2),
                  "reference_speed_mm_s": reference, "error_mm_s": round(mean - reference, 2),
                  "error_percent": round((mean - reference) / reference * 100, 2),
                  "recorded_at": time.time()}
        overhead_calibrations.add_speed_validation(device_id, result)
        return {"camera_id": camera_id, "device_id": device_id, **result}

    @app.get("/api/cameras/{camera_id}/stream")
    def camera_stream(camera_id: int, device_id: str | None = None, presentation: bool = False):
        if camera_id not in discovered_cameras:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        if presentation and not device_id:
            raise HTTPException(422, "請選擇具有裝置識別碼的鏡頭。")

        def can_share():
            if not dynamic_runner.busy():
                return True
            main = dynamic_runner.preview_camera
            return bool(presentation and main and dynamic_runner.vision.running()
                        and camera_id != main[0] and device_id != main[1])

        def check_shared_preview():
            if not can_share():
                raise HTTPException(409, "運轉中的主辨識鏡頭由 08 獨占，請使用主辨識影像來源。")
            overhead_identity(camera_id, device_id)
            if overhead_window_manager.is_open() or getattr(camera_window_manager, "is_open", lambda: False)():
                raise HTTPException(409, "桌面相機視窗已開啟，共用畫面無法取得相機。")

        def emit_frames(camera):
            while device_id is None or can_share():
                reader = getattr(hardware, "read_stream_frame", None)
                ok, frame = reader(camera_id, camera) if callable(reader) else camera.read()
                if not ok or frame is None:
                    return
                jpeg = frame_encoder(frame)
                if jpeg:
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                time.sleep(0.2 if presentation else CAMERA_STREAM_INTERVAL_SECONDS)

        def frames():
            # ``stream_camera`` keeps a single handle exclusive to this manager
            # while allowing the thumbnail and modal to share it.  The generator
            # releases its subscription on disconnect or a rescan.
            if device_id is None:
                with hardware.stream_camera(camera_id) as camera:
                    yield from emit_frames(camera)
                return
            with ExitStack() as lease:
                try:
                    # Serialize opening the shared camera with 08's hardware handoff.
                    with arm_guard("right"):
                        check_shared_preview()
                        camera = lease.enter_context(hardware.stream_camera(camera_id))
                except (HTTPException, RuntimeError, ValueError):
                    return
                yield from emit_frames(camera)

        if device_id is not None:
            # Identify the stream without opening a preflight device handle.
            check_shared_preview()
            return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")

        # Check discovery/ownership before sending a successful response.  The
        # short-lived context is immediately released; the response generator
        # obtains its own subscription when the client begins consuming frames.
        try:
            with hardware.stream_camera(camera_id):
                pass
        except Exception as error:
            raise _error(error)
        return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.get("/api/cameras/{camera_id}/snapshot")
    def camera_snapshot(camera_id: int):
        if camera_id not in discovered_cameras:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        try:
            with hardware.stream_camera(camera_id) as camera:
                reader = getattr(hardware, "read_stream_frame", None)
                ok, frame = reader(camera_id, camera) if callable(reader) else camera.read()
            jpeg = frame_encoder(frame) if ok and frame is not None else None
            if not jpeg:
                raise RuntimeError("Camera did not provide a frame for snapshot.")
        except Exception as error:
            raise _error(error)
        return Response(
            content=jpeg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.post("/api/cameras/{camera_id}/freeze-frame", status_code=201)
    async def freeze_camera_frame(camera_id: int, request: Request):
        await _json_object(request)
        if camera_id not in discovered_cameras:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        try:
            freeze = getattr(hardware, "freeze_camera_frame", None)
            if callable(freeze):
                ok, frame = freeze(camera_id)
            else:
                with hardware.stream_camera(camera_id) as camera:
                    reader = getattr(hardware, "read_stream_frame", None)
                    ok, frame = reader(camera_id, camera) if callable(reader) else camera.read()
            jpeg = frame_encoder(frame) if ok and frame is not None else None
            if not jpeg:
                raise RuntimeError("Camera did not provide a frame to freeze.")
        except Exception as error:
            raise _error(error)
        token = secrets.token_urlsafe(24)
        captured_at = time.time()
        frozen_frames[token] = {"camera_id": camera_id, "expires_at": time.monotonic() + frozen_frame_ttl_seconds,
                                "captured_at": captured_at, "sha256": hashlib.sha256(jpeg).hexdigest()}
        data_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        return {"camera_id": camera_id, "frame_token": token, "image_data_url": data_url,
                "captured_at": captured_at, "expires_in_seconds": frozen_frame_ttl_seconds}

    @app.post("/api/cameras/{camera_id}/calibrations", status_code=201)
    async def camera_calibration(camera_id: int, request: Request):
        payload = await _json_object(request)
        if camera_id not in discovered_cameras:
            raise HTTPException(422, "Camera was not discovered during the latest rescan.")
        if payload.get("confirmed") is not True:
            raise HTTPException(423, "Camera calibration requires confirmed: true.")
        frame_token = payload.get("frame_token")
        frame_metadata = frozen_frames.pop(frame_token, None) if isinstance(frame_token, str) else None
        if not isinstance(frame_metadata, Mapping) or frame_metadata.get("camera_id") != camera_id:
            raise HTTPException(423, "A valid frozen frame token for this camera is required.")
        if not isinstance(frame_metadata.get("expires_at"), (int, float)) or time.monotonic() > frame_metadata["expires_at"]:
            raise HTTPException(423, "Frozen frame token has expired; freeze a new frame.")
        observations = payload.get("observations")
        if not isinstance(observations, dict):
            raise HTTPException(422, "observations must map marker IDs to frozen-frame pixels.")
        try:
            homography, normalized, errors = _normalize_camera_observations(observations)
        except Exception as error:
            raise _error(error)
        calibration = {"camera_id": camera_id, "pixel_to_world_homography": homography.tolist(), "observations": normalized,
                       "frame_token": frame_token, "frame_captured_at": frame_metadata["captured_at"],
                       "frame_sha256": frame_metadata["sha256"]}
        try:
            def save_calibration(profile):
                calibrations = profile.setdefault("camera_calibrations", {})
                if not isinstance(calibrations, dict):
                    raise ValueError("camera_calibrations must be a mapping")
                calibrations[str(camera_id)] = calibration
            revision = _derived_draft(store, payload, _required_string(payload, "arm_id"), save_calibration)
        except Exception as error:
            raise _error(error)
        return {"camera_id": camera_id, "pixel_to_world_homography": homography.tolist(),
                "fit_error_mm": {"mean": sum(errors) / len(errors), "max": max(errors)}, "frozen_frame": {"token": frame_token, "captured_at": frame_metadata["captured_at"]},
                "workstation_id": payload["workstation_id"], "arm_id": payload["arm_id"], "revision": revision,
                "status": "draft"}

    @app.post("/api/cameras/{camera_id}/validations")
    async def camera_validation(camera_id: int, request: Request):
        payload = await _json_object(request)
        try:
            from conveyor_camera_calibration import transform_pixel_to_world
            from conveyor_coordinate_validation import calculate_error_mm
            profile = _profile_from_store(
                store,
                _required_string(payload, "workstation_id"),
                _required_string(payload, "arm_id"),
                _required_string(payload, "revision"),
            )
            calibrations = profile.get("camera_calibrations")
            if not isinstance(calibrations, Mapping) or not isinstance(calibrations.get(str(camera_id)), Mapping):
                raise ValueError("No calibration for this camera exists in the selected profile revision.")
            import numpy as np
            matrix = np.asarray(calibrations[str(camera_id)]["pixel_to_world_homography"], dtype=float)
            pixel, expected = payload["pixel"], payload["expected_world_mm"]
            predicted = transform_pixel_to_world(matrix, (float(pixel[0]), float(pixel[1])))
            return {"camera_id": camera_id, "predicted_world_mm": predicted,
                    "error_mm": calculate_error_mm(predicted, (float(expected[0]), float(expected[1]))), "frozen_frame": True,
                    "workstation_id": payload["workstation_id"], "arm_id": payload["arm_id"], "revision": payload["revision"]}
        except Exception as error:
            raise _error(error)

    @app.post("/api/arms/{arm_id}/axis-tests", status_code=201)
    async def axis_test(arm_id: str, request: Request):
        payload = await _json_object(request)
        try:
            mapping = AxisMapping(payload["axis_mapping"])
            axis = _required_string(payload, "world_axis")
            amount = payload["increment_mm"]
            robot_axis, robot_amount = mapping.map_world_increment(axis, amount)
        except Exception as error:
            raise _error(error)
        return {"arm_id": arm_id, "preview_only": True, "robot_axis": robot_axis, "increment_mm": robot_amount,
                "physical_validation_required": True}

    @app.get("/api/arms/{arm_id}/teaching-points")
    def list_teaching_points(arm_id: str, workstation_id: str, revision: str):
        try:
            profile = store.read_revision(workstation_id, arm_id, revision)
            return {"workstation_id": workstation_id, "arm_id": arm_id, "revision": revision,
                    "teaching_points": _normalized_teaching_points(profile)}
        except Exception as error:
            raise _error(error)

    @app.post("/api/arms/{arm_id}/teaching-points", status_code=201)
    async def teach_point(arm_id: str, request: Request):
        payload = await _json_object(request)
        if hardware.arm is None:
            raise HTTPException(423, "The controller is not connected.")
        try:
            with arm_guard("right"):
                status = hardware.arm.get_status(disable_debug=True)
            if str(getattr(status, "state", "")).lower() != "idle":
                raise RuntimeError("The controller must be Idle before recording a teaching point.")
            cartesian = getattr(status, "cartesian")
            point = {"id": _required_string(payload, "point_id"), "cartesian": {axis: getattr(cartesian, axis) for axis in "xyzabc"}}
            has_world_x = "world_x_mm" in payload
            has_world_y = "world_y_mm" in payload
            if has_world_x != has_world_y:
                raise ValueError("world_x_mm and world_y_mm must be supplied together.")
            if has_world_x:
                point["world_x_mm"] = _finite_number(payload["world_x_mm"], "world X")
                point["world_y_mm"] = _finite_number(payload["world_y_mm"], "world Y")
            def add_point(profile):
                points = profile.setdefault("teaching_points", [])
                if not isinstance(points, list): raise ValueError("teaching_points must be a list")
                points[:] = [item for item in points if not isinstance(item, dict) or item.get("id") != point["id"]]
                points.append(point)
            revision = _derived_draft(store, payload, arm_id, add_point)
            return {"arm_id": arm_id, "point": point, "revision": revision, "recorded": True, "status": "draft"}
        except Exception as error:
            raise _error(error)

    @app.post("/api/arms/{arm_id}/height-layers", status_code=201)
    async def create_height_layer(arm_id: str, request: Request):
        payload = await _json_object(request)
        for key in ("raw_z_mm", "approach_z_mm"):
            if not _finite_numeric(payload.get(key)):
                raise HTTPException(422, f"{key} must be a finite number.")
        layer = {"id": payload.get("layer_id", f"z-{payload['raw_z_mm']}"), "raw_z_mm": float(payload["raw_z_mm"]), "approach_z_mm": float(payload["approach_z_mm"]), "validated": False, "measured": False}
        try:
            revision = _derived_draft(store, payload, arm_id, lambda profile: profile.setdefault("height_layers", []).append(layer))
        except Exception as error: raise _error(error)
        return {"arm_id": arm_id, "layer": layer, "revision": revision, "status": "draft"}

    @app.post("/api/arms/{arm_id}/height-layers/{layer_id}/fit")
    async def fit_height_layer(arm_id: str, layer_id: str, request: Request):
        payload = await _json_object(request)
        point_ids = payload.get("teaching_point_ids")
        validation_id = payload.get("validation_point_id")
        if not isinstance(point_ids, list) or not 4 <= len(point_ids) <= 6 or not all(isinstance(item, str) and item.strip() for item in point_ids):
            raise HTTPException(422, "Provide four to six non-empty teaching_point_ids.")
        if len(set(point_ids)) != len(point_ids):
            raise HTTPException(422, "Teaching point IDs must be unique.")
        if not isinstance(validation_id, str) or not validation_id.strip() or validation_id in point_ids:
            raise HTTPException(422, "validation_point_id must name one excluded teaching point.")
        try:
            workcell = _required_string(payload, "workstation_id")
            source = store.read_revision(workcell, arm_id, _required_string(payload, "revision"))
            available = {point["id"]: point for point in _normalized_teaching_points(source)}
            selected = [available[point_id] for point_id in point_ids]
            validation_point = available[validation_id]
            if not all(point["fit_usable"] for point in [*selected, validation_point]):
                raise ValueError("Every selected and excluded teaching point needs measured world XY and raw Cartesian XYZ.")
            layers = source.get("height_layers")
            if not isinstance(layers, list):
                raise ValueError("height_layers must be a list")
            layer = next((item for item in layers if isinstance(item, Mapping) and item.get("id") == layer_id), None)
            if layer is None:
                raise ValueError("Unknown height layer.")
            layer_z = _finite_number(layer.get("raw_z_mm"), "height layer raw Z")
            _finite_number(layer.get("approach_z_mm"), "height layer approach Z")
            if not all(math.isclose(point["raw_cartesian"]["z"], layer_z, abs_tol=0.01) for point in [*selected, validation_point]):
                raise ValueError("Teaching points must be measured at the selected height layer raw Z.")
            fit, excluded = _fit_height_transform(selected, validation_point)
            provenance = {"generator": "server_height_fit_v1",
                          "signature": _signed_fit_evidence(evidence_secret, layer_id, layer_z, fit, excluded)}
        except Exception as error:
            raise _error(error)
        def apply_fit(profile):
            layers = profile.get("height_layers")
            if not isinstance(layers, list): raise ValueError("height_layers must be a list")
            for layer in layers:
                if isinstance(layer, dict) and layer.get("id") == layer_id:
                    layer.update({"world_to_robot": fit, "fit_teaching_point_ids": point_ids,
                                  "excluded_validation": excluded, "fit_provenance": provenance,
                                  "validated": False, "measured": True})
                    return
            raise ValueError("Unknown height layer.")
        try: revision = _derived_draft(store, payload, arm_id, apply_fit)
        except Exception as error: raise _error(error)
        return {"arm_id": arm_id, "layer_id": layer_id, "fit": fit, "excluded_validation": excluded, "validated": False,
                "validation_required": True, "revision": revision, "status": "draft"}

    def _joint_preview(payload: Mapping[str, Any]) -> dict[str, Any]:
        profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
        if profile.get("joint_pose_command_verified") is not True:
            raise MotionLockedError("The joint pose command is locked until physical verification succeeds.")
        limits = {name: JointLimit(*limits) for name, limits in profile.get("joint_limits", {}).items()}
        errors = validate_joint_pose(payload.get("pose", {}), limits, tuple(f"J{i}" for i in range(1, 7)))
        speed_error = validate_speed(payload.get("speed"), profile.get("safety_settings", {}).get("minimum_speed"), profile.get("safety_settings", {}).get("maximum_speed"))
        if errors or speed_error:
            raise MotionValidationError(str({"pose": errors, "speed": speed_error}));
        return {"valid": True, "preview_only": True, "revision": profile["revision"]["id"]}

    def _require_initialized() -> None:
        if initialization.status()["initialized"] is not True:
            raise HTTPException(423, "The controller must be initialized before motion execution.")

    def _temporary_confirmed(payload: Mapping[str, Any]) -> None:
        if payload.get("confirmed") is not True:
            raise HTTPException(423, "Motion execution requires confirmed: true.")

    def _require_world_motion_evidence(profile: Mapping[str, Any], raw_z_mm: object) -> None:
        """World motion uses a transform, so require the corresponding recorded evidence server-side."""
        summary = _profile_evidence_summary(profile)
        if not summary["axis_mapping_recorded"]:
            raise MotionLockedError("World motion is locked until a complete axis mapping is recorded.")
        if not summary["xy_registration_recorded"]:
            raise MotionLockedError("World motion is locked until a valid world-to-robot XY registration is recorded.")
        if summary["height_layers"]["invalid"]:
            raise MotionLockedError("World motion is locked because height-layer evidence is malformed.")
        raw_z = _finite_number(raw_z_mm, "raw Z")
        layers = profile.get("height_layers")
        if not isinstance(layers, list):
            raise MotionLockedError("World motion is locked until measured and validated height evidence is recorded.")
        for layer in layers:
            if not isinstance(layer, Mapping) or layer.get("measured") is not True or layer.get("validated") is not True:
                continue
            try:
                if (math.isclose(_finite_number(layer.get("raw_z_mm"), "height layer raw Z"), raw_z, abs_tol=0.01)
                        and _finite_numeric(layer.get("approach_z_mm"))
                        and _affine_like_recorded(layer.get("world_to_robot"))):
                    return
            except ValueError:
                continue
        raise MotionLockedError("World motion is locked until the requested height has measured and validated transform evidence.")

    @app.post("/api/motion/joint-preview")
    async def joint_preview(request: Request):
        try: return _joint_preview(await _json_object(request))
        except Exception as error: raise _error(error)

    @app.post("/api/motion/joint-execute")
    def joint_execute(payload: dict[str, Any] = Depends(_json_object)):
        if payload.get("confirmed") is not True: raise HTTPException(423, "Motion execution requires confirmed: true.")
        try:
            profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
            _require_initialized()
            motion.send_joint_pose(profile, payload.get("pose", {}), payload.get("speed"))
            return {"executed": True}
        except Exception as error: raise _error(error)

    @app.post("/api/motion/world-approach-preview")
    async def world_preview(request: Request):
        payload = await _json_object(request)
        try:
            profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
            _require_world_motion_evidence(profile, payload.get("raw_z_mm"))
            world_x = motion._finite(payload.get("world_x_mm"), "world X")
            world_y = motion._finite(payload.get("world_y_mm"), "world Y")
            raw_z = motion._finite(payload.get("raw_z_mm"), "raw Z")
            speed = motion._validated_speed(profile, payload.get("speed"))
            layer = motion._validated_height_layer(profile, raw_z)
            approach_z = motion._finite(layer.get("approach_z_mm"), "approach Z")
            travel_z = motion._finite(motion._safety_settings(profile).get("travel_z_mm"), "travel Z")
            if travel_z < approach_z:
                raise MotionValidationError("travel Z must be at or above the selected approach Z")
            from right_arm_world_approach_test import predict_robot_xy
            target_x, target_y = predict_robot_xy(layer["world_to_robot"], world_x, world_y)
            motion._validate_raw_xy_envelope(profile, target_x, target_y)
            return {"valid": True, "preview_only": True, "revision": profile["revision"]["id"], "speed": speed,
                    "robot_target_mm": {"x": target_x, "y": target_y, "travel_z": travel_z, "approach_z": approach_z}}
        except Exception as error: raise _error(error)

    @app.post("/api/motion/world-approach-execute")
    def world_execute(payload: dict[str, Any] = Depends(_json_object)):
        if payload.get("confirmed") is not True: raise HTTPException(423, "Motion execution requires confirmed: true.")
        try:
            profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
            _require_initialized()
            _require_world_motion_evidence(profile, payload.get("raw_z_mm"))
            motion.safe_world_approach(profile, payload.get("world_x_mm"), payload.get("world_y_mm"), payload.get("raw_z_mm"), payload.get("speed"))
            return {"executed": True}
        except Exception as error: raise _error(error)

    def _raw_cartesian_preview(payload: Mapping[str, Any]) -> dict[str, Any]:
        profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
        raw_x = motion._finite(payload.get("raw_x_mm"), "raw Cartesian X")
        raw_y = motion._finite(payload.get("raw_y_mm"), "raw Cartesian Y")
        raw_z = motion._finite(payload.get("raw_z_mm"), "raw Cartesian Z")
        speed = motion._validated_speed(profile, payload.get("speed"))
        motion._validate_raw_xy_envelope(profile, raw_x, raw_y)
        motion._validate_raw_z_envelope(profile, raw_z)
        travel_z = motion._finite(motion._safety_settings(profile).get("travel_z_mm"), "travel Z")
        motion._validate_raw_z_envelope(profile, travel_z)
        return {"valid": True, "preview_only": True, "revision": profile["revision"]["id"], "speed": speed,
                "raw_target_mm": {"x": raw_x, "y": raw_y, "z": raw_z, "minimum_travel_z": travel_z}}

    @app.post("/api/motion/raw-robot/preview")
    async def raw_cartesian_preview(request: Request):
        try:
            return _raw_cartesian_preview(await _json_object(request))
        except Exception as error:
            raise _error(error)

    @app.post("/api/motion/raw-robot/execute")
    def raw_cartesian_execute(payload: dict[str, Any] = Depends(_json_object)):
        if payload.get("confirmed") is not True:
            raise HTTPException(423, "Motion execution requires confirmed: true.")
        try:
            profile = _active_profile(store, _required_string(payload, "workstation_id"), _required_string(payload, "arm_id"), payload.get("revision"))
            _require_initialized()
            motion.safe_raw_cartesian(profile, payload.get("raw_x_mm"), payload.get("raw_y_mm"), payload.get("raw_z_mm"), payload.get("speed"))
            return {"executed": True}
        except Exception as error:
            raise _error(error)

    def available_arm_port(arm_id: str, payload: dict[str, Any]) -> str:
        port = _required_string(payload, "port")
        if arm_id == "left" and dynamic_config_file.is_file():
            config = json.loads(dynamic_config_file.read_text(encoding="utf-8"))
            port = validate_port(port, config.get("arms", {}).get("right", {}).get("port"))
        if isinstance(hardware, HardwareManager):
            hardware.check_arm_port(arm_id, port)
        return port

    def register_arm_control(profile: ArmProfile):
        arm_id = profile.arm_id
        controller = initialization_by_arm[arm_id]
        base_profile = profile
        operating_path = profile.data_dir / "operating_settings.json"
        operating = arm_operating_settings.read(operating_path, base_profile)
        profile = arm_operating_settings.effective_profile(base_profile, operating)
        teaching_file = "teaching_points.json"
        model_file = "world_to_robot_affine.json"
        box_file = "box_poses.json"
        workspace_file = "vertical_workspace.json"

        def route(method, suffix, *, legacy_prefix="/api/right-arm", legacy_suffix=None, **options):
            def register(endpoint):
                app.add_api_route(f"/api/arms/{arm_id}/{suffix}", endpoint, methods=[method], **options)
                if arm_id == "right" and legacy_prefix is not None:
                    app.add_api_route(f"{legacy_prefix}/{legacy_suffix or suffix}", endpoint, methods=[method], **options)
                return endpoint
            return register

        def check_dynamic_owner():
            if arm_id == "right" or dynamic_runner.mode != "check":
                refuse_while_dynamic_running()

        def workspace_verified():
            if arm_id == "right":
                return profile.workspace_verified
            receipt = project_root / "robot_control_web" / "data" / "left_workspace_verification.json"
            try:
                record = json.loads(receipt.read_bytes())
                model = profile.source_file(model_file)
                return (
                    record.get("schema_version") == 1
                    and record.get("arm_id") == "left"
                    and record.get("operator_confirmed") is True
                    and record.get("model_sha256") == hashlib.sha256(model.read_bytes()).hexdigest()
                    and record.get("operating_settings_sha256") == hashlib.sha256(operating_path.read_bytes()).hexdigest()
                )
            except (OSError, AttributeError, ValueError):
                return False

        def require_verified_workspace():
            if not workspace_verified():
                raise HTTPException(423, "左手臂的工作範圍驗證未保存，或換算模型、操作限位已變更。")

        def check_left_absolute_start():
            if arm_id == "left":
                require_verified_workspace()
                refuse_while_dynamic_running()
                if timing_runner.running():
                    raise HTTPException(423, "手臂計時正在執行，請先停止。")
                pose = _temporary_current_cartesian_pose()
                for axis, bounds in profile.cartesian_limits.items():
                    _bounded_number(pose[axis], f"左臂目前 {axis.upper()}", bounds)

        @route("GET", "operating-settings", legacy_prefix=None)
        def read_operating_settings():
            return {"settings": deepcopy(operating), "saved": operating_path.exists(),
                    "source_file": operating_path.relative_to(project_root).as_posix()}

        @route("POST", "operating-settings", legacy_prefix=None)
        def save_operating_settings(payload: dict[str, Any] = Depends(_json_object)):
            nonlocal operating, profile
            try:
                if payload.get("confirmed") is not True:
                    raise InitializationSafetyError("請先確認要套用到目前手臂。")
                value = arm_operating_settings.validate(payload.get("settings"), base_profile)
                with arm_guard(arm_id):
                    refuse_while_dynamic_running()
                    if value["port"]:
                        available_arm_port(arm_id, {"port": value["port"]})
                    arm_operating_settings.write(operating_path, value)
                    operating = value
                    profile = arm_operating_settings.effective_profile(base_profile, value)
                return read_operating_settings() | {"applied": True, "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("GET", "status", legacy_prefix=None)
        def arm_status():
            return {"arm_id": arm_id, "label": profile.label, "lanes": list(profile.lanes),
                    "arm_connected": arm_handle(arm_id) is not None, "initialization": controller.status(),
                    "workspace_verified": workspace_verified()}

        @route("POST", "connect", legacy_prefix="/api/hardware")
        def connect_hardware(payload: dict[str, Any] = Depends(_json_object)):
            try:
                with arm_guard(arm_id):
                    check_dynamic_owner()
                    return controller.connect(available_arm_port(arm_id, payload), payload.get("confirmed"))
            except Exception as error:
                raise _error(error)

        def homing_capture_options(payload):
            directory = store.root / "homing_captures"
            if arm_id != "right":
                directory = directory / arm_id
            return {"capture_dir": directory} if payload.get("record_homing") is True else {}

        @route("POST", "initialize", legacy_prefix="/api/hardware")
        def initialize_hardware(payload: dict[str, Any] = Depends(_json_object)):
            try:
                with arm_guard(arm_id):
                    check_dynamic_owner()
                    return controller.initialize(
                        available_arm_port(arm_id, payload), payload.get("confirmed"), payload.get("workspace_clear"),
                        **homing_capture_options(payload),
                    )
            except Exception as error:
                raise _error(error)

        @route("POST", "unlock", legacy_prefix="/api/hardware")
        def unlock_hardware(payload: dict[str, Any] = Depends(_json_object)):
            try:
                with arm_guard(arm_id):
                    if arm_id == "left":
                        check_dynamic_owner()
                    return controller.unlock_only(payload.get("confirmed"))
            except Exception as error:
                raise _error(error)

        @route("POST", "home", legacy_prefix="/api/hardware")
        def home_hardware(payload: dict[str, Any] = Depends(_json_object)):
            try:
                with arm_guard(arm_id):
                    if arm_id == "left":
                        check_dynamic_owner()
                    return controller.home_again(
                        payload.get("confirmed"), payload.get("workspace_clear"), **homing_capture_options(payload)
                    )
            except Exception as error:
                raise _error(error)

        def _temporary_arm_ready() -> Any:
            if arm_id == "left":
                check_dynamic_owner()
            if controller.status()["initialized"] is not True:
                raise HTTPException(423, "The controller must be initialized before motion execution.")
            arm = arm_handle(arm_id)
            if arm is None:
                raise MotionLockedError("The controller is not connected.")
            connected = getattr(arm, "connected", True)
            if callable(connected):
                connected = connected()
            if connected is not True:
                raise MotionLockedError("The controller is not connected.")
            try:
                status = arm.get_status(disable_debug=True)
            except Exception as error:
                raise MotionLockedError("The controller status could not be read.") from error
            if not is_idle_state(getattr(status, "state", None)):
                raise MotionLockedError("The controller must be Idle before motion can start.")
            return arm

        def _temporary_speed(payload: Mapping[str, Any]) -> float:
            return _bounded_number(payload.get("speed", operating["default_speed"]), "speed", profile.speed_limits)

        def _temporary_feedrate(speed: float) -> int:
            """Use the same controller feedrate scale for every temporary motion mode."""
            return int(speed * 60)

        def _temporary_suction_action(value: object) -> tuple[str, str]:
            action = value.strip().lower() if isinstance(value, str) else ""
            actions = {
                "suction_on": "pump_suction",
                "suction_off": "pump_off",
                "blow": "pump_blowing",
            }
            if action not in actions:
                raise ValueError("action must be suction_on, suction_off, or blow.")
            return action, actions[action]

        def _temporary_increment(value: object, unit_label: str) -> float:
            increment = _finite_number(value, unit_label)
            if increment == 0 or abs(increment) > profile.max_increment:
                raise ValueError(f"{unit_label} must be non-zero and no greater than {profile.max_increment:g}.")
            return increment

        def _temporary_cartesian_axis(value: object) -> str:
            axis = value.upper() if isinstance(value, str) else ""
            if axis not in {"X", "Y", "Z"}:
                raise ValueError("axis must be X, Y, or Z.")
            return axis

        def _temporary_joint(value: object) -> tuple[str, int]:
            joint = value.upper() if isinstance(value, str) else ""
            if joint not in profile.joint_limits:
                raise ValueError("joint must be J1 through J6.")
            return joint, int(joint[1:])

        def _temporary_joint_axis(joint: str) -> str:
            return {"J1": "X", "J2": "Y", "J3": "Z", "J4": "A", "J5": "B", "J6": "C"}[joint]

        def _temporary_validate_joint_pose(pose: Mapping[str, Any]) -> dict[str, float]:
            """Validate a complete absolute pose against the configured joint limits."""
            return {
                joint: _bounded_number(pose.get(joint), joint, bounds)
                for joint, bounds in profile.joint_limits.items()
            }

        def _temporary_joint_pose(payload: Mapping[str, Any]) -> dict[int, float]:
            source = payload.get("pose")
            if not isinstance(source, Mapping):
                raise ValueError("pose must contain J1 through J6.")
            normalized = _temporary_validate_joint_pose(source)
            return {int(joint[1:]): value for joint, value in normalized.items()}

        def _temporary_teaching_path(filename: str) -> Path:
            return profile.source_file(filename)

        def source_label(filename: str) -> str:
            return _temporary_teaching_path(filename).relative_to(project_root).as_posix()

        def _temporary_read_json(filename: str, empty: dict[str, Any]) -> dict[str, Any]:
            path = _temporary_teaching_path(filename)
            if not path.exists():
                return deepcopy(empty)
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(f"{filename} must contain a JSON object.")
            return payload

        def _temporary_write_json(filename: str, payload: Mapping[str, Any]) -> None:
            path = _temporary_teaching_path(filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(f"{path.suffix}.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            temporary.replace(path)

        def _temporary_invalidate_teaching_model() -> bool:
            path = _temporary_teaching_path(model_file)
            if not path.exists():
                return False
            path.unlink()
            return True

        def _temporary_point_id(value: object) -> str:
            point_id = _required_string({"point_id": value}, "point_id").upper()
            if len(point_id) > 16 or not all(char.isascii() and (char.isalnum() or char in "_-") for char in point_id):
                raise ValueError("point_id must use 1-16 ASCII letters, digits, _ or -.")
            return point_id

        def _temporary_current_cartesian_pose() -> dict[str, float]:
            arm = _temporary_arm_ready()
            try:
                status = arm.get_status(disable_debug=True)
                cartesian = getattr(status, "cartesian")
                return {axis: _finite_number(getattr(cartesian, axis), f"controller Cartesian {axis.upper()}") for axis in "xyzabc"}
            except Exception as error:
                raise MotionLockedError("The controller Cartesian pose could not be read.") from error

        def _temporary_current_pose() -> dict[str, float]:
            pose = _temporary_current_cartesian_pose()
            if any(abs(pose[axis]) > TEMP_ARM_ORIENTATION_TOLERANCE_DEG for axis in "abc"):
                raise MotionLockedError("Teaching is locked because A/B/C must be within 0.5 degrees of vertical.")
            return pose

        def _temporary_current_joint_pose() -> dict[str, float]:
            arm = _temporary_arm_ready()
            try:
                status = arm.get_status(disable_debug=True)
                angles = getattr(status, "angle")
                # The SDK exposes joint 1-3 as a/b/c and joint 4-6 as x/y/z.
                pose = {
                    joint: _finite_number(getattr(angles, attribute), joint)
                    for joint, attribute in (("J1", "a"), ("J2", "b"), ("J3", "c"),
                                             ("J4", "x"), ("J5", "y"), ("J6", "z"))
                }
            except Exception as error:
                raise MotionLockedError("The controller joint pose could not be read.") from error
            return pose

        def _temporary_box_poses() -> list[dict[str, Any]]:
            payload = _temporary_read_json(box_file, {"poses": []})
            poses = payload.get("poses", [])
            if not isinstance(poses, list):
                raise ValueError(f"{source_label(box_file)} poses must be a list.")
            return poses

        def _temporary_box_pose_id(value: object) -> str:
            return _temporary_point_id(value)

        def _temporary_vertical_workspace() -> dict[str, Any]:
            payload = _temporary_read_json(workspace_file, {
                "reference": None,
                "samples": [],
            })
            samples = payload.get("samples", [])
            if not isinstance(samples, list):
                raise ValueError(f"{source_label(workspace_file)} samples must be a list.")
            reference = payload.get("reference")
            if reference is not None and not isinstance(reference, Mapping):
                raise ValueError(f"{source_label(workspace_file)} reference must be an object or null.")
            return {"reference": dict(reference) if isinstance(reference, Mapping) else None, "samples": samples}

        def _temporary_tool_down_orientation(cartesian: Mapping[str, Any]) -> dict[str, float]:
            orientation = {
                axis: _finite_number(cartesian.get(axis), f"tool orientation {axis.upper()}")
                for axis in "abc"
            }
            if any(abs(orientation[axis]) > TEMP_ARM_ORIENTATION_TOLERANCE_DEG for axis in "abc"):
                raise MotionLockedError(
                    "Tool-down reference requires A/B/C to be within "
                    f"{TEMP_ARM_ORIENTATION_TOLERANCE_DEG:g} degrees of vertical."
                )
            return orientation

        def _temporary_orientation_matches_reference(cartesian: Mapping[str, Any], reference: Mapping[str, Any]) -> bool:
            expected = reference.get("cartesian_orientation")
            if not isinstance(expected, Mapping):
                return False
            try:
                return all(
                    math.isclose(
                        _finite_number(cartesian.get(axis), f"controller Cartesian {axis.upper()}"),
                        _finite_number(expected.get(axis), f"reference orientation {axis.upper()}"),
                        abs_tol=TEMP_ARM_ORIENTATION_TOLERANCE_DEG,
                    )
                    for axis in "abc"
                )
            except ValueError:
                return False

        def _temporary_vertical_workspace_sample_id(value: object) -> str:
            return _temporary_point_id(value)

        def _temporary_teaching_points() -> list[dict[str, Any]]:
            payload = _temporary_read_json(teaching_file, {"points": []})
            points = payload.get("points", [])
            if not isinstance(points, list):
                raise ValueError(f"{source_label(teaching_file)} points must be a list.")
            return points

        def _temporary_normalized_points() -> list[dict[str, Any]]:
            return _normalized_teaching_points({"teaching_points": _temporary_teaching_points()})

        def _temporary_target_z(value: object) -> float:
            return _bounded_number(value, "target_z_mm", profile.cartesian_limits["z"])

        @route("GET", "limits")
        def temporary_arm_limits():
            limits = {
                "cartesian": {axis: {"min": bounds[0], "max": bounds[1]} for axis, bounds in profile.cartesian_limits.items()},
                "joints": {joint: {"min": bounds[0], "max": bounds[1]} for joint, bounds in profile.joint_limits.items()},
                "speed": {"min": profile.speed_limits[0], "max": profile.speed_limits[1]},
                "default_speed": operating["default_speed"],
                "default_step": operating["default_step"],
                "max_increment": profile.max_increment,
                "temporary_arm_only": arm_id == "right",
            }
            if arm_id == "left":
                limits["workspace_verified"] = workspace_verified()
            return limits

        @route("GET", "existing-world-model")
        def existing_arm_world_model():
            legacy_model = project_root / "right_arm_world_to_robot_affine.json"
            model_path = legacy_model if arm_id == "right" else _temporary_teaching_path(model_file)
            if not model_path.exists():
                raise HTTPException(404, f"{model_path.name} was not found under {model_path.parent}.")
            try:
                source = json.loads(model_path.read_text(encoding="utf-8"))
                if not isinstance(source, Mapping):
                    raise ValueError("model JSON must be an object.")
                return {"source_file": model_path.name, "model": _normalize_world_affine_model(source)}
            except Exception as error:
                raise _error(error)

        @route("GET", "teaching-pose")
        def temporary_arm_teaching_pose():
            """Read the physical pose for teaching; this route never sends a move."""
            try:
                with arm_guard(arm_id):
                    return {"cartesian": _temporary_current_pose(), "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("GET", "joint-pose")
        def temporary_arm_joint_pose():
            """Read the current J1-J6 pose without moving the arm."""
            try:
                with arm_guard(arm_id):
                    _temporary_arm_ready()
                    return {"joints": _temporary_current_joint_pose(), "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("GET", "box-pose")
        def temporary_arm_box_pose():
            """Read the current Cartesian and joint pose without moving the arm."""
            try:
                with arm_guard(arm_id):
                    return {
                        "cartesian": _temporary_current_cartesian_pose(),
                        "joints": _temporary_current_joint_pose(),
                        "motion_sent": False,
                    }
            except Exception as error:
                raise _error(error)

        @route("GET", "box-poses")
        def temporary_arm_box_poses():
            try:
                return {"poses": _temporary_box_poses(), "source_file": source_label(box_file)}
            except Exception as error:
                raise _error(error)

        @route("POST", "box-poses", status_code=201)
        def temporary_arm_record_box_pose(payload: dict[str, Any] = Depends(_json_object)):
            if payload.get("record_confirmed") is not True:
                raise HTTPException(423, "Recording a box pose requires record_confirmed: true.")
            try:
                grid_id = _temporary_box_pose_id(payload.get("grid_id"))
                with arm_guard(arm_id):
                    cartesian = _temporary_current_cartesian_pose()
                    joints = _temporary_current_joint_pose()
                    _temporary_validate_joint_pose(joints)
                    poses = _temporary_box_poses()
                    exists = any(isinstance(item, Mapping) and item.get("grid_id") == grid_id for item in poses)
                    if exists and payload.get("overwrite") is not True:
                        raise RuntimeError(f"Box pose {grid_id} already exists; set overwrite: true to replace it.")
                    pose = {
                        "grid_id": grid_id,
                        "cartesian": cartesian,
                        "joints": joints,
                        "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    poses = [item for item in poses if not isinstance(item, Mapping) or item.get("grid_id") != grid_id]
                    poses.append(pose)
                    _temporary_write_json(box_file, {
                        "schema_version": 1,
                        "purpose": f"temporary {arm_id}-arm fixed box-grid poses",
                        "poses": poses,
                    })
                return {"recorded": True, "overwritten": exists, "pose": pose,
                        "source_file": source_label(box_file), "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("POST", "box-poses/{grid_id}/execute")
        def temporary_arm_execute_box_pose(grid_id: str, payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            require_verified_workspace()
            try:
                normalized_id = _temporary_box_pose_id(grid_id)
                speed = _temporary_speed(payload)
                pose = next((item for item in _temporary_box_poses()
                             if isinstance(item, Mapping) and item.get("grid_id") == normalized_id), None)
                if not isinstance(pose, Mapping) or not isinstance(pose.get("joints"), Mapping):
                    raise HTTPException(404, f"Box pose {normalized_id} was not found.")
                joint_pose = _temporary_joint_pose({"pose": pose["joints"]})
                if arm_id == "left":
                    xyz = pose.get("cartesian", {})
                    for axis, bounds in profile.cartesian_limits.items():
                        _bounded_number(xyz.get(axis), f"盒位 {axis.upper()}", bounds)
                with arm_guard(arm_id):
                    check_left_absolute_start()
                    arm = _temporary_arm_ready()
                    arm.set_joint_angle(joint_pose, speed=_temporary_feedrate(speed), is_relative=False, wait_ok=True)
                return {"executed": True, "grid_id": normalized_id, "speed": speed,
                        "pose": pose, "suction_command_sent": False}
            except Exception as error:
                raise _error(error)

        @route("GET", "vertical-workspace")
        def temporary_arm_vertical_workspace():
            try:
                workspace = _temporary_vertical_workspace()
                return {
                    "reference": workspace["reference"],
                    "samples": workspace["samples"],
                    "source_file": source_label(workspace_file),
                    "interpolation_supported": False,
                }
            except Exception as error:
                raise _error(error)

        @route("POST", "vertical-workspace/reference", status_code=201)
        def temporary_arm_record_vertical_workspace_reference(payload: dict[str, Any] = Depends(_json_object)):
            if payload.get("record_confirmed") is not True:
                raise HTTPException(423, "Recording the tool-down reference requires record_confirmed: true.")
            try:
                with arm_guard(arm_id):
                    workspace = _temporary_vertical_workspace()
                    samples_reset = bool(workspace["samples"])
                    if samples_reset and payload.get("reset_samples") is not True:
                        raise HTTPException(
                            409,
                            "Replacing the tool-down reference requires reset_samples: true because existing workspace samples use the old reference.",
                        )
                    cartesian = _temporary_current_cartesian_pose()
                    orientation = _temporary_tool_down_orientation(cartesian)
                    joints = _temporary_current_joint_pose()
                    reference = {
                        "cartesian_orientation": orientation,
                        "recorded_cartesian": cartesian,
                        "recorded_joints": joints,
                        "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    _temporary_write_json(workspace_file, {
                        "schema_version": 1,
                        "purpose": f"{arm_id}-arm manually verified tool-down workspace samples",
                        "reference": reference,
                        "samples": [],
                    })
                return {
                    "recorded": True,
                    "reference": reference,
                    "samples_reset": samples_reset,
                    "source_file": source_label(workspace_file),
                    "motion_sent": False,
                }
            except Exception as error:
                raise _error(error)

        @route("POST", "vertical-workspace/samples", status_code=201)
        def temporary_arm_record_vertical_workspace_sample(payload: dict[str, Any] = Depends(_json_object)):
            if payload.get("record_confirmed") is not True:
                raise HTTPException(423, "Recording a safe workspace sample requires record_confirmed: true.")
            try:
                sample_id = _temporary_vertical_workspace_sample_id(payload.get("sample_id"))
                layer_id = _temporary_point_id(payload.get("layer_id"))
                with arm_guard(arm_id):
                    workspace = _temporary_vertical_workspace()
                    reference = workspace["reference"]
                    if reference is None:
                        raise MotionLockedError("Record a tool-down reference before recording workspace samples.")
                    cartesian = _temporary_current_cartesian_pose()
                    if not _temporary_orientation_matches_reference(cartesian, reference):
                        raise MotionLockedError("Current A/B/C no longer match the recorded tool-down reference.")
                    joints = _temporary_current_joint_pose()
                    samples = workspace["samples"]
                    exists = any(isinstance(item, Mapping) and item.get("sample_id") == sample_id for item in samples)
                    if exists and payload.get("overwrite") is not True:
                        raise RuntimeError(f"Workspace sample {sample_id} already exists; set overwrite: true to replace it.")
                    sample = {
                        "sample_id": sample_id,
                        "layer_id": layer_id,
                        "cartesian": cartesian,
                        "joints": joints,
                        "robot_radius_mm": round(math.hypot(cartesian["x"], cartesian["y"]), 3),
                        "robot_polar_angle_deg": round(math.degrees(math.atan2(cartesian["y"], cartesian["x"])), 3),
                        "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    samples = [item for item in samples if not isinstance(item, Mapping) or item.get("sample_id") != sample_id]
                    samples.append(sample)
                    _temporary_write_json(workspace_file, {
                        "schema_version": 1,
                        "purpose": f"{arm_id}-arm manually verified tool-down workspace samples",
                        "reference": reference,
                        "samples": samples,
                    })
                return {
                    "recorded": True,
                    "overwritten": exists,
                    "sample": sample,
                    "source_file": source_label(workspace_file),
                    "motion_sent": False,
                }
            except Exception as error:
                raise _error(error)

        @route("POST", "vertical-workspace/samples/{sample_id}/execute")
        def temporary_arm_execute_vertical_workspace_sample(sample_id: str, payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            require_verified_workspace()
            try:
                normalized_id = _temporary_vertical_workspace_sample_id(sample_id)
                speed = _temporary_speed(payload)
                workspace = _temporary_vertical_workspace()
                reference = workspace["reference"]
                if reference is None:
                    raise MotionLockedError("No tool-down reference has been recorded.")
                sample = next((item for item in workspace["samples"]
                               if isinstance(item, Mapping) and item.get("sample_id") == normalized_id), None)
                if not isinstance(sample, Mapping) or not isinstance(sample.get("cartesian"), Mapping):
                    raise HTTPException(404, f"Workspace sample {normalized_id} was not found.")
                cartesian = sample["cartesian"]
                x = _bounded_number(cartesian.get("x"), "sample x", profile.cartesian_limits["x"])
                y = _bounded_number(cartesian.get("y"), "sample y", profile.cartesian_limits["y"])
                z = _bounded_number(cartesian.get("z"), "sample z", profile.cartesian_limits["z"])
                orientation = reference.get("cartesian_orientation")
                if not isinstance(orientation, Mapping):
                    raise ValueError("Tool-down reference orientation is invalid.")
                a, b, c = (_finite_number(orientation.get(axis), f"reference orientation {axis.upper()}") for axis in "abc")
                command = format_absolute_move(x=x, y=y, z=z, a=a, b=b, c=c, speed=speed)
                with arm_guard(arm_id):
                    check_left_absolute_start()
                    arm = _temporary_arm_ready()
                    arm.send_msg(command, wait_ok=True, wait_idle=True)
                return {
                    "executed": True,
                    "sample_id": normalized_id,
                    "command": command,
                    "tool_down_locked": True,
                    "suction_command_sent": False,
                }
            except Exception as error:
                raise _error(error)

        # The unprefixed teaching-points route is already used by profile revisions.
        @route("GET", "web-teaching-points", legacy_suffix="teaching-points")
        def temporary_arm_teaching_points():
            try:
                return {"points": _temporary_normalized_points(), "source_file": source_label(teaching_file)}
            except Exception as error:
                raise _error(error)

        @route("DELETE", "teaching-points/{point_id}", legacy_prefix=None)
        @route("DELETE", "web-teaching-points/{point_id}", legacy_suffix="teaching-points/{point_id}")
        def temporary_arm_delete_teaching_point(point_id: str):
            try:
                with arm_guard(arm_id):
                    normalized_id = _temporary_point_id(point_id)
                    points = _temporary_teaching_points()
                    remaining = [item for item in points if not isinstance(item, Mapping) or item.get("id") != normalized_id]
                    if len(remaining) == len(points):
                        raise HTTPException(404, f"Teaching point {normalized_id} was not found.")
                    _temporary_write_json(teaching_file, {
                        "schema_version": 1,
                        "purpose": f"temporary {arm_id}-arm low-Z world-to-robot teaching",
                        "points": remaining,
                    })
                    return {
                        "deleted": True,
                        "point_id": normalized_id,
                        "points": _normalized_teaching_points({"teaching_points": remaining}),
                        "source_file": source_label(teaching_file),
                        "model_invalidated": _temporary_invalidate_teaching_model(),
                        "motion_sent": False,
                    }
            except Exception as error:
                raise _error(error)

        @route("POST", "web-teaching-points", legacy_suffix="teaching-points", status_code=201)
        def temporary_arm_record_teaching_point(payload: dict[str, Any] = Depends(_json_object)):
            if payload.get("record_confirmed") is not True:
                raise HTTPException(423, "Recording requires record_confirmed: true after the suction cup is aligned.")
            try:
                point_id = _temporary_point_id(payload.get("point_id"))
                world_x = _finite_number(payload.get("world_x_mm"), "world_x_mm")
                world_y = _finite_number(payload.get("world_y_mm"), "world_y_mm")
                target_z = _temporary_target_z(payload.get("target_z_mm"))
                with arm_guard(arm_id):
                    pose = _temporary_current_pose()
                    if not math.isclose(pose["z"], target_z, abs_tol=TEMP_ARM_TEACHING_Z_TOLERANCE_MM):
                        raise MotionLockedError(
                            f"Teaching pose Z={pose['z']:.2f} mm is not within {TEMP_ARM_TEACHING_Z_TOLERANCE_MM:g} mm of target Z={target_z:.2f} mm."
                        )
                    points = _temporary_teaching_points()
                    exists = any(isinstance(item, Mapping) and item.get("id") == point_id for item in points)
                    if exists and payload.get("overwrite") is not True:
                        raise RuntimeError(f"Teaching point {point_id} already exists; set overwrite: true to replace it.")
                    point = {
                        "id": point_id,
                        "world_x_mm": world_x,
                        "world_y_mm": world_y,
                        "target_z_mm": target_z,
                        "cartesian": pose,
                        "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    points = [item for item in points if not isinstance(item, Mapping) or item.get("id") != point_id]
                    points.append(point)
                    _temporary_write_json(teaching_file, {
                        "schema_version": 1,
                        "purpose": f"temporary {arm_id}-arm low-Z world-to-robot teaching",
                        "points": points,
                    })
                return {"recorded": True, "overwritten": exists, "point": point, "source_file": source_label(teaching_file),
                        "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("POST", "teaching-model", status_code=201)
        def temporary_arm_fit_teaching_model(payload: dict[str, Any] = Depends(_json_object)):
            point_ids = payload.get("teaching_point_ids")
            validation_id = payload.get("validation_point_id")
            if not isinstance(point_ids, list) or not 4 <= len(point_ids) <= 6 or not all(isinstance(item, str) and item.strip() for item in point_ids):
                raise HTTPException(422, "Provide four to six non-empty teaching_point_ids.")
            if len(set(point_ids)) != len(point_ids):
                raise HTTPException(422, "Teaching point IDs must be unique.")
            if not isinstance(validation_id, str) or not validation_id.strip() or validation_id in point_ids:
                raise HTTPException(422, "validation_point_id must name one excluded teaching point.")
            try:
                with arm_guard(arm_id):
                    target_z = _temporary_target_z(payload.get("target_z_mm"))
                    available = {point["id"]: point for point in _temporary_normalized_points()}
                    selected = [available[point_id] for point_id in point_ids]
                    validation = available[validation_id]
                    if not all(point["fit_usable"] for point in [*selected, validation]):
                        raise ValueError("Every selected and excluded point needs world XY and raw Cartesian XYZ.")
                    wrong_height = [point["id"] for point in [*selected, validation]
                                    if not math.isclose(point["raw_cartesian"]["z"], target_z, abs_tol=TEMP_ARM_TEACHING_Z_TOLERANCE_MM)]
                    if wrong_height:
                        raise ValueError(f"Points not measured near target Z={target_z:.2f} mm: {', '.join(wrong_height)}.")
                    fit, excluded = _fit_height_transform(selected, validation)
                    fit_summary = fit["fit"]
                    saved = _normalize_world_affine_model({
                        **fit,
                        "selected_point_ids": point_ids,
                        "mean_residual_mm": fit_summary["mean_residual_mm"],
                        "max_residual_mm": fit_summary["max_residual_mm"],
                    })
                    model = {
                        **saved,
                        "ok": True,
                        "model_type": f"temporary_{arm_id}_arm_world_xy_to_robot_xy",
                        "target_z_mm": target_z,
                        "selected_point_ids": point_ids,
                        "residuals_mm": fit_summary["residuals_mm"],
                        "excluded_validation": excluded,
                        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "source_file": source_label(model_file),
                    }
                    _temporary_write_json(model_file, model)
                    return {"model": model, "motion_sent": False}
            except Exception as error:
                raise _error(error)

        @route("GET", "teaching-model")
        def temporary_arm_teaching_model():
            try:
                model = _temporary_read_json(model_file, {})
                if not model:
                    raise HTTPException(404, "No web teaching model has been saved yet.")
                return {"model": model}
            except Exception as error:
                raise _error(error)

        @route("POST", "cartesian-jog")
        def temporary_arm_cartesian_jog(payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            try:
                axis = _temporary_cartesian_axis(payload.get("axis"))
                increment = _temporary_increment(payload.get("increment_mm"), "increment_mm")
                speed = _temporary_speed(payload)
                command = f"M20 G91 G1 {axis}{increment:g} F{_temporary_feedrate(speed)}"
                with arm_guard(arm_id):
                    arm = _temporary_arm_ready()
                    if not profile.workspace_verified or operating_path.exists():
                        current = _temporary_current_cartesian_pose()
                        for axis_name, bounds in profile.cartesian_limits.items():
                            _bounded_number(current[axis_name], f"current {axis_name}", bounds)
                        _bounded_number(current[axis.lower()] + increment, f"target {axis}", profile.cartesian_limits[axis.lower()])
                    arm.send_msg(command, wait_ok=True, wait_idle=True)
                return {"executed": True, "mode": "temporary_cartesian_jog", "command": command}
            except Exception as error:
                raise _error(error)

        @route("POST", "world-cartesian-jog", legacy_prefix=None)
        def world_cartesian_jog(payload: dict[str, Any] = Depends(_json_object)):
            try:
                directions = operating["directions"]
                if directions is None:
                    raise HTTPException(423, "請先儲存並核對 XYZ 世界方向。")
                axis = _temporary_cartesian_axis(payload.get("axis"))
                direction = directions[axis]
                amount = _temporary_increment(payload.get("increment_mm"), "increment_mm")
                return temporary_arm_cartesian_jog({
                    **payload, "axis": direction[1],
                    "increment_mm": -amount if direction[0] == "-" else amount,
                })
            except Exception as error:
                raise _error(error)

        @route("POST", "cartesian-target")
        def temporary_arm_cartesian_target(payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            require_verified_workspace()
            try:
                x = _bounded_number(payload.get("x"), "x", profile.cartesian_limits["x"])
                y = _bounded_number(payload.get("y"), "y", profile.cartesian_limits["y"])
                z = _bounded_number(payload.get("z"), "z", profile.cartesian_limits["z"])
                speed = _temporary_speed(payload)
                command = format_absolute_move(x=x, y=y, z=z, speed=speed)
                with arm_guard(arm_id):
                    check_left_absolute_start()
                    arm = _temporary_arm_ready()
                    arm.send_msg(command, wait_ok=True, wait_idle=True)
                return {"executed": True, "mode": "temporary_cartesian_target", "command": command}
            except Exception as error:
                raise _error(error)

        @route("POST", "joint-jog")
        def temporary_arm_joint_jog(payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            try:
                joint, joint_index = _temporary_joint(payload.get("joint"))
                increment = _temporary_increment(payload.get("increment_deg"), "increment_deg")
                speed = _temporary_speed(payload)
                axis = _temporary_joint_axis(joint)
                command = f"M21 G91 {axis}{increment:g} F{_temporary_feedrate(speed)}"
                with arm_guard(arm_id):
                    arm = _temporary_arm_ready()
                    current = _temporary_current_joint_pose()
                    if not profile.workspace_verified:
                        _temporary_validate_joint_pose(current)
                    target_value = current[joint] + increment
                    _bounded_number(target_value, joint, profile.joint_limits[joint])
                    arm.send_msg(command, wait_ok=True, wait_idle=True)
                return {"executed": True, "mode": "temporary_joint_jog", "joint": joint,
                        "joint_index": joint_index, "increment_deg": increment, "command": command}
            except Exception as error:
                raise _error(error)

        @route("POST", "joint-target")
        def temporary_arm_joint_target(payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            require_verified_workspace()
            try:
                pose = _temporary_joint_pose(payload)
                speed = _temporary_speed(payload)
                with arm_guard(arm_id):
                    check_left_absolute_start()
                    arm = _temporary_arm_ready()
                    arm.set_joint_angle(pose, speed=_temporary_feedrate(speed), is_relative=False, wait_ok=True)
                return {"executed": True, "mode": "temporary_joint_target", "pose": pose}
            except Exception as error:
                raise _error(error)

        @route("POST", "suction")
        def temporary_arm_suction(payload: dict[str, Any] = Depends(_json_object)):
            _temporary_confirmed(payload)
            try:
                action, method_name = _temporary_suction_action(payload.get("action"))
                with arm_guard(arm_id):
                    arm = _temporary_arm_ready()
                    method = getattr(arm, method_name, None)
                    if not callable(method):
                        raise MotionLockedError(f"The controller SDK does not expose {method_name}().")
                    method()
                return {
                    "executed": True,
                    "mode": "temporary_suction",
                    "action": action,
                    "arm_motion_sent": False,
                    "end_effector_command_sent": True,
                }
            except Exception as error:
                raise _error(error)

        if arm_id == "left":
            def pick_source_revision(raw):
                dependencies = {"config_sha256": hashlib.sha256(raw).hexdigest(),
                                "model": _temporary_read_json(model_file, {}),
                                "boxes": _temporary_read_json(box_file, {"poses": []})}
                return hashlib.sha256(json.dumps(dependencies, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

            @route("GET", "pick-setup", legacy_prefix=None)
            def read_left_pick_setup():
                try:
                    raw = dynamic_config_file.read_bytes()
                    config = json.loads(raw)
                    return {**left_pick_setup_defaults(config), "config_revision": hashlib.sha256(raw).hexdigest(),
                            "source_revision": pick_source_revision(raw)}
                except Exception as error:
                    raise _error(error)

            @route("POST", "pick-setup/preview", legacy_prefix=None)
            def preview_left_pick_setup(payload: dict[str, Any] = Depends(_json_object)):
                try:
                    with arm_guard("left"):
                        raw = dynamic_config_file.read_bytes()
                        config = json.loads(raw)
                        if payload.get("source_revision") != pick_source_revision(raw):
                            raise HTTPException(409, "已保存設定在量測後變更，請重新讀取並核對；未建立寫入預覽。")
                        model = _temporary_read_json(model_file, {})
                        return preview_left_pick(config, payload, model, _temporary_box_poses()) | {
                            "config_revision": hashlib.sha256(raw).hexdigest()}
                except Exception as error:
                    raise _error(error)

            @route("POST", "pick-setup/apply", legacy_prefix=None)
            def apply_left_pick_setup(payload: dict[str, Any] = Depends(_json_object)):
                try:
                    if payload.get("confirmed") is not True:
                        raise InitializationSafetyError("請先核對將寫入的左手臂設定。")
                    with arm_guard("left"):
                        refuse_while_dynamic_running()
                        raw = dynamic_config_file.read_bytes()
                        if (payload.get("draft") or {}).get("source_revision") != pick_source_revision(raw):
                            raise HTTPException(409, "校正或盒位資料已變動，請重新載入並預覽。")
                        if hashlib.sha256(raw).hexdigest() != payload.get("config_revision"):
                            raise ValueError("設定已變更，請重新預覽。")
                        config = json.loads(raw)
                        model = _temporary_read_json(model_file, {})
                        result = preview_left_pick(config, payload.get("draft", {}), model, _temporary_box_poses())
                        if result["missing"] or result["arms_left"] is None:
                            raise ValueError("左臂量測尚未完整，請先補齊預覽列出的資料。")
                        if result["arms_left"] != payload.get("preview"):
                            raise ValueError("量測資料已變更，請重新預覽後再套用。")
                        left = result["arms_left"]
                        left["enabled"] = payload.get("enable_left") is True
                        return apply_left_pick(dynamic_config_file, payload["config_revision"], left)
                except Exception as error:
                    raise _error(error)

        return _temporary_arm_ready, _temporary_speed, _temporary_current_pose

    profiles = arm_profiles(project_root, RIGHT_CARTESIAN_LIMITS)
    _temporary_right_arm_ready, _temporary_speed, _temporary_current_pose = register_arm_control(profiles["right"])
    register_arm_control(profiles["left"])

    # ------------------------------------------------------------------
    # 11 動作計時：帶速多趟平均、右手臂動作時間，供 08_動態吸取 使用
    # ------------------------------------------------------------------
    timing_store = motion_timing.TimingStore(project_root)
    timing_runner = motion_timing.TimingRunner(timing_store)
    dynamic_config_file = motion_timing.dynamic_config_path(project_root)

    @app.get("/api/studio/camera-tool/{device_id}")
    def studio_camera_tool(device_id: str):
        return camera_tool_payload(
            device_id, project_root=project_root, config_path=dynamic_config_file,
            cameras=(camera_info(index) for index in tuple(discovered_cameras)),
            peek=getattr(hardware, "peek_stream_sample", None), encode=frame_encoder,
            calibration_for=overhead_calibrations.get, dynamic_running=dynamic_runner.busy())

    @app.get("/api/studio/cloud")
    def studio_cloud_status():
        saved = read_outbox_status(project_root / "cloud_outbox.sqlite")
        counts = saved.get("counts") or {}
        return {"bridge_active": False, "transport_connected": False, "database_ack": None,
                "source": saved.get("source"), "outbox": {
                    "pending": sum(counts.get(key, 0) for key in ("pending", "in_flight", "retry_wait")) if saved.get("counts") is not None else None,
                    "broker_acked": counts.get("broker_ack") if saved.get("counts") is not None else None},
                "message": "相容傳輸器與生產事件來源尚未接入；此端點不建立連線或檔案。"}

    @app.post("/api/hardware/prepare-arms")
    def prepare_arms(payload: dict[str, Any] = Depends(_json_object)):
        try:
            action = payload.get("action")
            if action not in ("connect", "initialize", "home"):
                raise ValueError("請選擇連線、初始化或重新回 H。")
            raw_ports = _as_object(payload.get("ports"), "ports")
            if not raw_ports or set(raw_ports) - set(ARM_IDS):
                raise ValueError("請選擇要準備的右手臂或左手臂。")
            ports = {arm_id: _required_string(raw_ports, arm_id).strip().upper()
                     for arm_id in ARM_IDS if arm_id in raw_ports}
            if any(not re.fullmatch(r"COM[1-9][0-9]*", port) for port in ports.values()):
                raise ValueError("請為每支選取的手臂指定有效的 COM 連接埠。")
            if len(ports) != len(set(ports.values())):
                raise ValueError("兩支手臂不可使用同一個 COM 連接埠。")
            if payload.get("confirmed") is not True:
                raise InitializationSafetyError("請先核對所選手臂的 USB 與連接埠。")
            if action != "connect" and payload.get("workspace_clear") is not True:
                raise InitializationSafetyError("請確認工作區淨空且手臂互不干涉，再允許回 H。")

            completed = []
            with ExitStack() as stack:
                for arm_id in ports:
                    stack.enter_context(arm_guard(arm_id))
                refuse_while_dynamic_running()
                if timing_runner.running() or hardware.faulted:
                    raise RuntimeError("計時仍在執行或硬體回報故障，請先處理設備狀態。")

                # Check every selected port before resetting or homing any controller.
                before = {arm_id: initialization_by_arm[arm_id].status() for arm_id in ports}
                for arm_id, port in ports.items():
                    available_arm_port(arm_id, {"port": port})
                    status = before[arm_id]
                    connected = arm_handle(arm_id) is not None
                    if connected and (status["port"] or "").upper() != port:
                        raise RuntimeError(f"{profiles[arm_id].label}的連接埠已變更，請重新讀取或用個別操作重新連線。")
                    if action != "connect" and not connected:
                        raise RuntimeError(f"請先連線{profiles[arm_id].label}並核對連接埠。")

                for arm_id, port in ports.items():
                    controller = initialization_by_arm[arm_id]
                    status = before[arm_id]
                    try:
                        if action == "connect" and arm_handle(arm_id) is None:
                            status = controller.connect(port, True)
                        elif action == "initialize" and not (
                            status["initialized"] and is_idle_state(status["controller_state"])
                        ):
                            status = controller.initialize(port, True, True)
                        elif action == "home":
                            status = controller.home_again(True, True)
                        if not status["connected"] or (status["port"] or "").upper() != port:
                            raise RuntimeError("後端尚未確認連線與 COM 連接埠。")
                        if action != "connect" and not (
                            status["initialized"] and is_idle_state(status["controller_state"])
                        ):
                            raise RuntimeError("後端尚未確認完成回 H 並回到 Idle。")
                    except Exception as error:
                        failure = _error(error)
                        return JSONResponse(status_code=failure.status_code, content={
                            "detail": f"{profiles[arm_id].label}：{failure.detail}",
                            "failed_arm": arm_id,
                            "completed_arms": completed,
                        })
                    completed.append(arm_id)
            return {"completed_arms": completed}
        except Exception as error:
            raise _error(error)

    @app.get("/api/workstation")
    def workstation_overview():
        return build_workstation_snapshot(project_root, dynamic_config_file, profiles)

    studio_service = StudioService(
        project_root, dynamic_config_file, model_roots=[Path(project_root) / "models"],
        dynamic_running=lambda: bool(dynamic_runner.busy()),
        snapshot=lambda: build_workstation_snapshot(project_root, dynamic_config_file, profiles),
        models=lambda: [{**item, "path": overhead_models.get(item["id"])["path"]} for item in overhead_models.list_models()])
    register_studio_routes(app, studio_service, _json_object, _error)

    def _timing_overview() -> dict[str, Any]:
        data = timing_store.read()
        belt = motion_timing.belt_summary(data["belt_trials"])
        arms = motion_timing.arm_summary(data["arm_runs"])
        try:
            dynamic = motion_timing.read_dynamic_config(dynamic_config_file)
        except Exception as error:
            dynamic = {"found": False, "path": str(dynamic_config_file), "error": str(error)}
        return {"belt_trials": data["belt_trials"], "belt_summary": belt,
                "arm_runs": data["arm_runs"], "arm_summary": arms,
                "last_points": data["last_points"],
                "suggestions": motion_timing.suggestions(belt, arms),
                "runner": timing_runner.status(), "dynamic_config": dynamic,
                "limits": {axis: list(bounds) for axis, bounds in RIGHT_CARTESIAN_LIMITS.items()}}

    @app.get("/api/timing")
    def timing_overview():
        try:
            return _timing_overview()
        except Exception as error:
            raise _error(error)

    @app.post("/api/timing/belt-trials", status_code=201)
    async def timing_add_belt_trial(request: Request):
        payload = await _json_object(request)
        try:
            source = payload.get("source")
            if source == "camera":
                camera_id = int(payload.get("camera_id", -1))
                device_id = _required_string(payload, "device_id")
                pass_id = _required_string(payload, "pass_id")
                selected = next((row for row in overhead_live_status(camera_id, device_id)["speed_passes"]
                                 if row["pass_id"] == pass_id), None)
                if selected is None:
                    raise ValueError("這一趟不在目前鏡頭的紀錄裡；請重新整理。")
                problem = motion_timing.belt_pass_problem(selected)
                if problem:
                    raise ValueError(problem)
                trial = {"trial_id": f"camera:{pass_id}", "source": "camera", "device_id": device_id,
                         "track_id": selected["track_id"], "speed_mm_s": selected["speed_mm_s"],
                         "vx_mm_s": selected["vx_mm_s"], "vy_mm_s": selected["vy_mm_s"],
                         "duration_s": selected["duration_s"], "frame_count": selected["frame_count"]}
            elif source == "stopwatch":
                distance = _finite_number(payload.get("distance_mm"), "distance_mm")
                elapsed = _finite_number(payload.get("elapsed_s"), "elapsed_s")
                if distance <= 0 or elapsed <= 0:
                    raise ValueError("距離與秒數都必須大於 0。")
                trial = {"trial_id": f"stopwatch:{uuid4().hex[:10]}", "source": "stopwatch",
                         "distance_mm": distance, "elapsed_s": elapsed,
                         "speed_mm_s": round(distance / elapsed, 3)}
            else:
                raise ValueError("source 必須是 camera 或 stopwatch。")
            trial["note"] = str(payload.get("note", ""))[:60]
            trial["recorded_at"] = time.time()

            def add(data):
                if any(row.get("trial_id") == trial["trial_id"] for row in data["belt_trials"]):
                    raise HTTPException(409, "這一趟已經加入過了。")
                if len(data["belt_trials"]) >= motion_timing.MAX_BELT_TRIALS:
                    raise ValueError("帶速紀錄已滿，請先清空。")
                data["belt_trials"].append(trial)
            timing_store.update(add)
            return {"trial": trial, **_timing_overview()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/timing/belt-trials/delete")
    async def timing_delete_belt_trial(request: Request):
        payload = await _json_object(request)
        try:
            trial_id = payload.get("trial_id")
            def drop(data):
                if trial_id == "__all__":
                    data["belt_trials"] = []
                else:
                    data["belt_trials"] = [row for row in data["belt_trials"] if row.get("trial_id") != trial_id]
            timing_store.update(drop)
            return _timing_overview()
        except Exception as error:
            raise _error(error)

    @app.post("/api/timing/arm-runs/delete")
    async def timing_delete_arm_run(request: Request):
        payload = await _json_object(request)
        try:
            run_id = payload.get("run_id")
            if timing_runner.running():
                raise HTTPException(409, "量測執行中，結束後再刪除。")
            def drop(data):
                if run_id == "__all__":
                    data["arm_runs"] = []
                else:
                    data["arm_runs"] = [row for row in data["arm_runs"] if row.get("run_id") != run_id]
            timing_store.update(drop)
            return _timing_overview()
        except Exception as error:
            raise _error(error)

    @app.post("/api/timing/arm-run/start", status_code=201)
    async def timing_start_arm_run(request: Request):
        payload = await _json_object(request)
        _temporary_confirmed(payload)
        refuse_while_dynamic_running()
        try:
            kind = payload.get("kind")
            points = motion_timing.validate_points(kind, payload.get("points"), RIGHT_CARTESIAN_LIMITS)
            repeats = int(_finite_number(payload.get("repeats", 5), "repeats"))
            speed = _temporary_speed(payload)
            with motion.controller_command_guard():
                _temporary_current_pose()  # connected, initialized, Idle and suction cup vertical

            @contextmanager
            def open_session():
                with motion.controller_command_guard():
                    yield _temporary_right_arm_ready()

            def command_text(x, y, z, move_speed):
                return format_absolute_move(x=x, y=y, z=z, speed=move_speed)

            def read_pose(_arm):
                return _temporary_current_pose()

            timing_runner.start(kind=kind, points=points, repeats=repeats, speed=speed,
                                open_session=open_session, command_text=command_text, read_pose=read_pose)
            return _timing_overview()
        except RuntimeError as error:
            raise HTTPException(409, str(error))
        except Exception as error:
            raise _error(error)

    @app.post("/api/timing/arm-run/stop")
    async def timing_stop_arm_run(request: Request):
        await _json_object(request)
        return {"stop_requested": timing_runner.stop(), **_timing_overview()}

    @app.post("/api/timing/apply-to-dynamic")
    async def timing_apply_to_dynamic(request: Request):
        payload = await _json_object(request)
        _temporary_confirmed(payload)
        try:
            values = payload.get("values")
            if not isinstance(values, Mapping) or not values:
                raise ValueError("請至少選一個要寫入的數值。")
            result = motion_timing.apply_to_dynamic_config(dynamic_config_file, values)
            return {"applied": result, **_timing_overview()}
        except Exception as error:
            raise _error(error)

    # ---------------- 12 動態吸取：在網頁啟動／停止 08_動態吸取 的鏡頭與手臂程式
    presentation_run = None
    presentation_model = None
    dynamic_stop_task = None
    presentation_models_root = project_root / "models" / "presentation"
    presentation_models = {
        "yolov8n-s0": ("YOLOv8n · 12/09 · seed 0", "YOLOv8n-20261209-s0.pt",
                       "f78380d69c6f7722dfd5083a45eecb2f37f7375ded482488b9235916d69906d1"),
        "yolo11n-s0": ("YOLO11n · 12/09 · seed 0", "YOLO11n-20261209-s0.pt",
                       "f10b228cf00a8aa0c336cb099b72dc6eb8b1a2a805cb934df61707b6660c7ad8"),
    }

    def _presentation_model(config, model_id):
        if model_id == "configured":
            return Path(config.get("vision", {}).get("model_path") or "08 目前設定").name
        if not isinstance(model_id, str) or model_id not in presentation_models:
            raise HTTPException(422, "請從雙臂展示選擇已登錄的辨識模型。")
        label, filename, digest = presentation_models[model_id]
        model = presentation_models_root / filename
        if not model.is_file():
            raise HTTPException(422, f"找不到 {label} 的權重檔。")
        if hashlib.sha256(model.read_bytes()).hexdigest() != digest:
            raise HTTPException(422, f"{label} 的權重校驗不符，請選擇其他模型。")
        config["vision"]["model_path"] = str(model.resolve())
        return label

    def _validated_presentation_lead(raw):
        value = _finite_number(raw, "lead_time_s")
        if not 0.1 <= value <= 5.0:
            raise ValueError("共用提前量要在 0.1～5 秒之間。")
        return round(value, 2)

    def _presentation_lead():
        settings = json.loads(dynamic_config_file.read_bytes())
        return _validated_presentation_lead(settings["timing"]["lead_time_s"])

    def _review_path(model_id):
        if not isinstance(model_id,str) or model_id not in ("configured", *presentation_models):
            raise HTTPException(422,"請選擇已登錄模型")
        return project_root / "right_pair_reviews" / (model_id+".json")

    @app.post("/api/quick/right-pair/window")
    async def update_pair_window(request: Request):
        payload=await _json_object(request)
        _temporary_confirmed(payload)
        if dynamic_runner.busy() or timing_runner.running() or (dynamic_stop_task and not dynamic_stop_task.done()):
            raise HTTPException(409,"請等待運轉停止後再套用")
        try:
            key=payload.get("key","window")
            if key not in ("window","l4_offset"):
                raise ValueError("未知雙道設定")
            target = OFFSET_FILE if key=="l4_offset" else WINDOW_FILE
            value=(l4_offset if key=="l4_offset" else pair_window)(payload.get("seconds",False))
            if key=="l4_offset" and not 0.1<=round(_presentation_lead()+value,3)<=5:
                raise ValueError("共用提前量加上 L4 補償須在 0.1 到 5 秒之間")
            if payload.get("seconds") is None:
                raise ValueError("請輸入秒數")
            WINDOW_FILE.parent.mkdir(parents=True,exist_ok=True)
            temp=target.with_suffix(".tmp")
            temp.write_text(json.dumps(value),encoding="utf-8")
            temp.replace(target)
            return {"seconds":value}
        except (ValueError,OSError) as exc:
            raise HTTPException(422,str(exc))

    review_cache = {}
    def _pair_overview():
        state = pair_status(dynamic_runner)
        try:
            state["window_s"]=pair_window()
            state["l4_offset_s"]=l4_offset()
        except (OSError,ValueError):
            state["window_s"]=None
            state["l4_offset_s"]=None
        state["reviews"] = reviews = {}
        try:
            ids = [k for k in ("configured", *presentation_models) if _review_path(k).is_file()]
            if ids:
                raw, digest = pair_fingerprint(dynamic_runner.folder)
                for key in ids:
                    path = (dynamic_runner.folder/json.loads(raw)["vision"]["model_path"] if key=="configured"
                            else presentation_models_root/presentation_models[key][1])
                    if not path.is_file():
                        continue
                    stat = path.stat()
                    stamp = (str(path),stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
                    if review_cache.get(key,(None,))[0] != stamp:
                        review_cache[key] = stamp, hashlib.sha256(path.read_bytes()).hexdigest()
                    weights = review_cache[key][1]  # Display only. Start always hashes the file again.
                    products = reviewed_products(_review_path(key),key,digest,weights)
                    if products:
                        reviews[key] = products
        except (OSError,KeyError,ValueError,TypeError):
            reviews.clear()
        return state

    @app.post("/api/quick/right-pair/review")
    async def right_pair_review(request: Request):
        payload=await _json_object(request)
        _temporary_confirmed(payload)
        key=payload.get("model_id")
        try:
            save_review(_review_path(key),dynamic_runner,key,payload.get("review_id"))
        except (ValueError,OSError) as exc:
            raise HTTPException(409,str(exc))
        return {"saved":True}

    def _dynamic_overview(since_vision: int = 0, since_arm: int = 0):
        try:
            config = motion_timing.read_dynamic_config(dynamic_config_file)
        except Exception as error:
            config = {"found": False, "path": str(dynamic_config_file), "error": str(error)}
        run = dynamic_runner.status(since_vision, since_arm)
        active_presentation = (
            presentation_run is not None and run["busy"] and run["mode"] == "live"
            and run["arm"]["started_at"] == presentation_run
        )
        try:
            next_lead = _presentation_lead()
        except (OSError, KeyError, ValueError, TypeError):
            next_lead = None
        left_offset = _left_lead_offset()
        return {**run, "config": config, "presentation_supported": True,
                "left_lead_offset_supported": True,
                "left_lead_offset_s": left_offset,
                "desktop_presentation_supported": True,
                "fixed_belt_prediction": getattr(dynamic_runner.arm,"fixed_belt_prediction",False),
                "presentation_lead_edit_supported": True,
                "shared_lead_supported": True,
                "right_pair": _pair_overview(),
                "pickup_modes": {c.side: {"follow": c.follow, "approved": c.status(dynamic_runner)["approved"]}
                                 for c in (dynamic_runner.transfer, dynamic_runner.right_transfer)},
                "presentation_models": [
                    {"id": model_id, "label": label, "available": (presentation_models_root / filename).is_file()}
                    for model_id, (label, filename, _) in presentation_models.items()
                ],
                "presentation_model": presentation_model if active_presentation else None,
                "next_presentation_lead_s": next_lead,
                "presentation_lead_s": dynamic_runner.presentation_lead_s if active_presentation else None,
                "presentation_video_supported": True,
                "presentation_video_active": active_presentation and dynamic_runner.embedded_preview,
                "presentation_run": presentation_run if active_presentation else None,
                "device_key": device_keys.status(),
                "website_arm_connected": hardware.arm is not None,
                "manual_recovery": getattr(dynamic_runner.arm, "recovery", None),
                "overhead_window_open": overhead_window_manager.is_open(),
                "timing_running": timing_runner.running()}

    @app.get("/api/dynamic-run")
    def dynamic_run_status(since_vision: int = 0, since_arm: int = 0):
        return _dynamic_overview(since_vision, since_arm)

    def _save_shared_lead(payload):
        if dynamic_runner.busy() or timing_runner.running() or (dynamic_stop_task is not None and not dynamic_stop_task.done()):
            raise HTTPException(409, "請等運轉與計時結束後再調整共用提前量。")
        value = _validated_presentation_lead(payload.get("lead_time_s"))
        saved = _presentation_lead()
        if "source_lead_time_s" in payload and _validated_presentation_lead(payload["source_lead_time_s"]) != saved:
            raise HTTPException(409, "共用提前量已有變更，請核對新值後再儲存。")
        offset = _left_lead_offset()
        if offset:
            left_lead_total(value, offset)
        return motion_timing.apply_to_dynamic_config(dynamic_config_file, {"lead_time_s": value}) if saved != value else None

    def _left_lead_offset():
        try:
            return left_lead_offset(json.loads(dynamic_config_file.read_bytes()))
        except (OSError, KeyError, ValueError, TypeError):
            return None

    @app.post("/api/dynamic-run/left-lead-offset")
    async def edit_left_lead_offset(request: Request):
        payload = await _json_object(request)
        try:
            if dynamic_runner.busy() or timing_runner.running() or (dynamic_stop_task is not None and not dynamic_stop_task.done()):
                raise HTTPException(409, "請等運轉與計時結束後再調整左臂額外提前量。")
            settings = json.loads(dynamic_config_file.read_bytes())
            value = left_lead_offset({"timing": {"left_lead_offset_s": payload.get("left_lead_offset_s")}})
            saved = left_lead_offset(settings)
            if "source_left_lead_offset_s" in payload and payload["source_left_lead_offset_s"] != saved:
                raise HTTPException(409, "左臂額外提前量已有變更，請核對新值後再儲存。")
            left_lead_total(_presentation_lead(), value)
            applied = motion_timing.set_timing_number(dynamic_config_file, "left_lead_offset_s", value) if value != saved else None
            return {"applied": applied, **_dynamic_overview(10**9, 10**9)}
        except Exception as error:
            raise _error(error)

    @app.post("/api/dynamic-run/presentation/lead-time")
    async def edit_presentation_lead(request: Request):
        payload = await _json_object(request)
        try:
            _save_shared_lead(payload)
            return _dynamic_overview(10**9, 10**9)
        except Exception as error:
            raise _error(error)

    @app.get("/api/dynamic-run/presentation/frame/snapshot")
    def presentation_frame():
        jpeg = dynamic_runner.preview_jpeg()
        if jpeg is None:
            return Response(status_code=204)
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/dynamic-run/show")
    def dynamic_run_show():
        overview = _dynamic_overview(10**9, 10**9)        # 不帶訊息行，只要數字
        show = dynamic_runner.show()                       # 從「清空畫面」之後重算
        keys = ("running", "started_at", "ended_at", "exit_code")
        return {"mode": overview["mode"], "busy": overview["busy"], "config": overview["config"],
                "presentation_lead_s": overview["presentation_lead_s"],
                "run_arms": overview["run_arms"],
                "vision": {**{k: overview["vision"][k] for k in keys}, "counts": show.pop("vision_counts")},
                "arm": {**{k: overview["arm"][k] for k in keys}, "counts": show.pop("arm_counts")},
                **show}

    @app.post("/api/dynamic-run/show/clear")
    async def dynamic_run_show_clear(request: Request):
        await _json_object(request)
        return {"cleared_at": dynamic_runner.clear_view()}

    @app.post("/api/dynamic-run/start", status_code=201)
    async def dynamic_run_start(request: Request):
        return _start_dynamic_run(await _json_object(request), presentation=False)

    @app.post("/api/dynamic-run/presentation/start", status_code=201)
    async def dynamic_run_presentation_start(request: Request):
        return _start_dynamic_run(await _json_object(request), presentation=True)

    @app.post("/api/quick/right-pair/start", status_code=201)
    async def right_pair_start(request: Request):
        payload = await _json_object(request)
        if payload.get("mode") not in ("dry","live") or payload.get("route_confirmed") is not True:
            raise HTTPException(422,"請確認右臂兩個工作點與送盒路線")
        return _start_dynamic_run({"mode":payload["mode"], "confirmed":payload.get("confirmed"),
                                   "skip_box":False, "upload":False, "dry_verified":payload.get("dry_verified"), "model_id":payload.get("model_id","configured")},
                                  presentation=False, paired=True)

    def _start_dynamic_run(payload, *, presentation: bool, paired=False):
        nonlocal presentation_run, presentation_model
        mode = payload.get("mode")
        if presentation and (mode != "live" or payload.get("upload") is True):
            raise HTTPException(422, "雙臂展示只接受不上傳的實吸模式。")
        if mode in ("dry", "live"):
            _temporary_confirmed(payload)
        try:
            if timing_runner.running():
                raise RuntimeError("11 頁的手臂計時還在執行，請先停止。")
            if callable(getattr(camera_window_manager, "is_open", None)) and camera_window_manager.is_open():
                raise RuntimeError("01 相機視窗還開著，請先按 S 存檔再關閉。")
            if dynamic_runner.busy() or (dynamic_stop_task is not None and not dynamic_stop_task.done()):
                raise RuntimeError("動態吸取已在執行，請先按停止。")
            # Validate selection before giving up any active website connections.
            pair = None
            if paired:
                if not isinstance(dynamic_runner.arm, RetainedArmProcess):
                    raise HTTPException(409,"本服務不支援右臂接續")
                if dynamic_runner.right_transfer.follow:
                    raise HTTPException(409,"請先將右臂切回原地吸取")
                raw,digest=pair_fingerprint(dynamic_runner.folder)
                pair=RightPair(raw,repeat=mode=="live")
                model_id = payload["model_id"]
                label = _presentation_model(pair.config, model_id)
                pair.select_model(dynamic_runner.folder, model_id, label)
                review_path = _review_path(model_id)
                if mode=="live":
                    pair.allowed = reviewed_products(review_path,model_id,digest,pair.model_digest,pair)
                    if payload.get("dry_verified") is not True or not pair.allowed:
                        raise HTTPException(409,"請先到 01 完成同模型、同設定的雙道空跑並儲存驗證")
                plan=dynamic_runner.prepare_run(mode)
                if set(plan[0]) != {"left","right"}:
                    raise HTTPException(409,"右臂雙道模式需要同時啟用左右臂，左臂依單件排程運作")
            else:
                plan = dynamic_runner.prepare_run(mode)
            for check in (dynamic_runner.transfer, dynamic_runner.right_transfer):
                check.validate(dynamic_runner, mode, plan[0])
            if presentation and set(plan[0]) != {"left", "right"}:
                raise HTTPException(409, "雙臂展示需要左右臂均已啟用。")
            preview_options = {}
            model_label = None
            desktop = presentation and payload.get("desktop_view") is True
            if paired:
                preview_options["presentation_config"] = pair.config
            if "model_id" in payload and not (desktop or paired):
                raise HTTPException(422, "辨識模型選項僅供雙臂分流展示使用。")
            if presentation and (desktop or payload.get("embedded_preview") is True):
                run_config = json.loads(dynamic_config_file.read_text(encoding="utf-8"))
                camera = run_config["camera"]
                index, device_id = camera.get("index"), camera.get("device_id")
                if type(index) is not int or not isinstance(device_id, str) or not device_id:
                    raise HTTPException(422, "08 尚未保存主辨識鏡頭的索引及裝置識別碼。")
                overhead_identity(index, device_id)
                preview_options["preview_camera"] = (index, device_id)
                if desktop:
                    model_label = _presentation_model(run_config, payload.get("model_id", "configured"))
                    run_config["timing"]["lead_time_s"] = _presentation_lead()
                    preview_options["presentation_config"] = run_config
            upload = payload.get("upload") is True and mode == "live"
            api_key = str(payload.get("api_key") or "").strip()
            if upload and api_key and payload.get("remember_key") is True:
                device_keys.save(api_key)          # 加密存在這台電腦，下次留空就用它
            if upload and not api_key:
                api_key = device_keys.load()
            with arm_guard("right"), (arm_guard("left") if mode != "check" else nullcontext()):
                overhead_window_manager.close()
                if isinstance(dynamic_runner.arm, RetainedArmProcess):
                    if mode != "check":
                        arm_settings = json.loads(dynamic_config_file.read_text(encoding="utf-8"))["arms"]
                        dynamic_runner.arm.prepare({name: arm_settings[name]["port"] for name in plan[0]})
                elif mode == "check":
                    release_right_hardware()
                    initialization.reset()
                else:
                    try:
                        if isinstance(hardware, HardwareManager):
                            hardware.close()
                        else:
                            release_right_hardware()
                    finally:
                        for arm_id, controller in initialization_by_arm.items():
                            if arm_handle(arm_id) is None:
                                controller.reset()
                if mode == "dry" and payload.get("right_transfer_check") is True:
                    preview_options["right_transfer_check"] = True
                if pair:
                    if pair_fingerprint(dynamic_runner.folder)[1]!=digest:
                        raise HTTPException(409,"設定已變更，請重新核對")
                    if mode=="dry" and PAIR_DRY_RUN_REQUIRED:
                        review_path.unlink(missing_ok=True)
                    pair.install(dynamic_runner.arm.program)
                    dynamic_runner.pair_digest=digest
                dynamic_runner.pair_run=pair
                dynamic_runner.start(mode, upload=upload, api_key=api_key,
                                     skip_box=payload.get("skip_box") is not False,
                                     plan=plan, **preview_options)
            presentation_run = dynamic_runner.arm.status(10**9)["started_at"] if presentation else None
            presentation_model = model_label
            return _dynamic_overview()
        except Exception as error:
            if isinstance(dynamic_runner.arm, RetainedArmProcess):
                dynamic_runner.arm.cancel_prepared()
            raise _error(error)

    @app.post("/api/dynamic-run/stop")
    async def dynamic_run_stop(request: Request):
        await _json_object(request)
        return await _stop_dynamic_run()

    @app.post("/api/dynamic-run/presentation/stop")
    async def dynamic_run_presentation_stop(request: Request):
        payload = await _json_object(request)
        active = _dynamic_overview(10**9, 10**9)["presentation_run"]
        if active is None or payload.get("presentation_run") != active:
            raise HTTPException(409, "目前運轉與這次展示不符，沒有送出停止指令。")
        return await _stop_dynamic_run()

    async def _stop_dynamic_run():
        nonlocal dynamic_stop_task
        try:
            if dynamic_stop_task is None or dynamic_stop_task.done():
                dynamic_stop_task = asyncio.create_task(asyncio.to_thread(dynamic_runner.stop))
            pair = getattr(dynamic_runner,"pair_run",None)
            stopped = await asyncio.shield(dynamic_stop_task)
            if pair and pair is dynamic_runner.pair_run and not dynamic_runner.busy():
                pair.stopped = True
            return {"stopped": stopped, **_dynamic_overview()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/dynamic-run/device-key/forget")
    async def dynamic_run_forget_key(request: Request):
        await _json_object(request)
        return {"forgotten": device_keys.forget(), **_dynamic_overview()}

    @app.post("/api/dynamic-run/arm-speed")
    async def dynamic_run_arm_speed(request: Request):
        payload = await _json_object(request)
        try:
            result = motion_timing.set_arm_speeds(dynamic_config_file, payload.get("travel_mm_s"),
                                                  payload.get("descend_mm_s"))
            return {"applied": result, **_dynamic_overview()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/dynamic-run/camera-exposure")
    async def dynamic_run_camera_exposure(request: Request):
        payload = await _json_object(request)
        try:
            result = motion_timing.set_camera_exposure(dynamic_config_file, payload.get("exposure"))
            return {"applied": result, **_dynamic_overview()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/dynamic-run/lead-time")
    async def dynamic_run_lead_time(request: Request):
        payload = await _json_object(request)
        try:
            result = _save_shared_lead(payload)
            return {"applied": result, **_dynamic_overview()}
        except Exception as error:
            raise _error(error)

    @app.post("/api/motion/stop")
    async def stop_motion(request: Request):
        await _json_object(request)
        # No unverified G-code is emitted here.  The physical E-stop remains the
        # authoritative immediate stop until the controller SDK's stop command
        # is independently verified for this hardware revision.
        return {"requested": True, "hardware_command_sent": False, "detail": "Use the physical emergency stop; software abort is not yet hardware-validated."}

    @app.post("/api/dynamic-pick/start")
    async def dynamic_pick(request: Request):
        await _json_object(request)
        raise HTTPException(423, "Dynamic picking is locked until physical prerequisites are validated.")

    return app


app = create_app()
