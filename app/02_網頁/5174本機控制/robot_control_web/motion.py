"""Conservative, profile-gated motion dispatch for one workstation at a time.

This module deliberately owns no serial connection and never imports the robot
SDK.  Its caller supplies an already-connected arm factory, which makes the
motion boundary testable with a fake arm and prevents incidental hardware use.
"""

from __future__ import annotations

import math
from contextlib import ExitStack, contextmanager
from numbers import Real
from threading import Lock, RLock
from typing import Any, Callable, Mapping

from right_arm_cartesian_jog import is_idle_state
from right_arm_world_approach_test import (
    ORIENTATION_TOLERANCE_DEG,
    format_absolute_move,
    predict_robot_xy,
)

from .contracts import JointLimit, validate_joint_pose, validate_speed
from .arm_registry import ARM_IDS


class MotionLockedError(RuntimeError):
    """Raised before dispatch when a required safety precondition is absent."""


class MotionValidationError(ValueError):
    """Raised for malformed, non-finite, or out-of-range motion requests."""


_controller_locks = {arm_id: RLock() for arm_id in ARM_IDS}
# Existing formal workstation profiles address the legacy right controller.
_motion_dispatch_lock = _controller_locks["right"]
_fault_latches_guard = Lock()
_fault_latch: tuple[str, str | None, str] | None = None


@contextmanager
def controller_command_guard(arm_id="right", *, message="Cannot send controller command while a workstation motion is active."):
    """Reserve the controller selected by this request."""
    lock = _controller_locks[arm_id]
    if not lock.acquire(blocking=False):
        raise MotionLockedError(message)
    try:
        yield
    finally:
        lock.release()


@contextmanager
def all_controller_command_guard(*, message="Cannot send controller command while a workstation motion is active."):
    """Reserve both controllers before touching shared hardware handles."""
    with ExitStack() as stack:
        for arm_id in ARM_IDS:
            stack.enter_context(controller_command_guard(arm_id, message=message))
        yield


def _is_finite_number(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


class MotionService:
    """Dispatch only validated joint poses and non-pick world approaches."""

    def __init__(
        self,
        arm_factory: Callable[[Mapping[str, Any]], Any],
        audit_sink: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._arm_factory = arm_factory
        self._audit_sink = audit_sink
        self.audit_events: list[dict[str, Any]] = []

    @contextmanager
    def rescan_guard(self):
        """Reserve both controller locks while hardware handles are rescanned."""
        with all_controller_command_guard(message="Cannot rescan while a workstation motion is active."):
            yield

    @contextmanager
    def controller_command_guard(self, arm_id="right"):
        """Reserve dispatch exclusively for a non-motion controller command.

        Connecting, unlocking, and homing can replace controller state or send
        controller commands.  They therefore must not overlap an executing
        motion, but also must not introduce a second synchronization domain.
        """
        with controller_command_guard(arm_id):
            yield

    def send_joint_pose(self, profile: Mapping[str, Any], pose: Mapping[str, object], speed: object) -> None:
        target = {"joint_pose": dict(pose) if isinstance(pose, Mapping) else pose, "speed": speed}
        try:
            self._send_joint_pose(profile, pose, speed)
        except (MotionLockedError, MotionValidationError) as error:
            self._audit(profile, target, "joint_pose", "rejected", error)
            raise

    def _send_joint_pose(self, profile: Mapping[str, Any], pose: Mapping[str, object], speed: object) -> None:
        """Send one complete absolute six-axis SDK joint command.

        Imported profiles are intentionally locked until the independent,
        low-speed physical joint-command check sets ``joint_pose_command_verified``.
        """
        workstation_id = self._validated_workstation(profile)
        if profile.get("joint_pose_command_verified") is not True:
            raise MotionLockedError("The joint pose command is locked until physical verification succeeds.")
        limits = self._joint_limits(profile)
        errors = validate_joint_pose(pose, limits, tuple(f"J{index}" for index in range(1, 7)))
        if errors:
            raise MotionValidationError(f"Invalid joint pose: {errors}")
        numeric_speed = self._validated_speed(profile, speed)

        if not _motion_dispatch_lock.acquire(blocking=False):
            raise MotionLockedError("A motion is already active globally.")
        try:
            self._assert_not_latched(workstation_id)
            arm = self._connected_idle_arm(profile)
            angles = {index: float(pose[f"J{index}"]) for index in range(1, 7)}
            # The SDK emits one absolute M21 G90 command when all six axes are
            # supplied together.  Do not split this into individual joint moves.
            try:
                arm.set_joint_angle(angles, speed=numeric_speed, is_relative=False, wait_ok=True)
            except Exception as error:
                self._latch(workstation_id, self._arm_id(profile), str(error))
                self._audit(profile, {"joint_pose": angles, "speed": numeric_speed}, "joint_pose", "error", error)
                raise
            self._audit(profile, {"joint_pose": angles, "speed": numeric_speed}, "joint_pose", "command")
        finally:
            _motion_dispatch_lock.release()

    def safe_world_approach(
        self,
        profile: Mapping[str, Any],
        world_x_mm: object,
        world_y_mm: object,
        raw_z_mm: object,
        speed: object,
    ) -> None:
        target = {"world_x_mm": world_x_mm, "world_y_mm": world_y_mm, "raw_z_mm": raw_z_mm, "speed": speed}
        try:
            self._safe_world_approach(profile, world_x_mm, world_y_mm, raw_z_mm, speed)
        except (MotionLockedError, MotionValidationError) as error:
            self._audit(profile, target, "validation", "rejected", error)
            raise

    def safe_raw_cartesian(
        self,
        profile: Mapping[str, Any],
        raw_x_mm: object,
        raw_y_mm: object,
        raw_z_mm: object,
        speed: object,
    ) -> None:
        """Move to a bounded raw Cartesian target using the same safe stages.

        Raw control deliberately bypasses the world transform, but never the
        validated revision, fixed orientation, speed, raw XYZ envelopes, Idle
        check, global serialization, or raise -> XY -> lower path.
        """
        target = {"raw_x_mm": raw_x_mm, "raw_y_mm": raw_y_mm, "raw_z_mm": raw_z_mm, "speed": speed}
        try:
            self._safe_raw_cartesian(profile, raw_x_mm, raw_y_mm, raw_z_mm, speed)
        except (MotionLockedError, MotionValidationError) as error:
            self._audit(profile, target, "raw_cartesian", "rejected", error)
            raise

    def _safe_raw_cartesian(
        self,
        profile: Mapping[str, Any],
        raw_x_mm: object,
        raw_y_mm: object,
        raw_z_mm: object,
        speed: object,
    ) -> None:
        workstation_id = self._validated_workstation(profile)
        target_x = self._finite(raw_x_mm, "raw Cartesian X")
        target_y = self._finite(raw_y_mm, "raw Cartesian Y")
        target_z = self._finite(raw_z_mm, "raw Cartesian Z")
        numeric_speed = self._validated_speed(profile, speed)
        self._validate_raw_xy_envelope(profile, target_x, target_y)
        self._validate_raw_z_envelope(profile, target_z)
        configured_travel_z = self._finite(self._safety_settings(profile).get("travel_z_mm"), "travel Z")

        if not _motion_dispatch_lock.acquire(blocking=False):
            raise MotionLockedError("A motion is already active globally.")
        try:
            self._assert_not_latched(workstation_id)
            arm = self._connected_idle_arm(profile)
            status = arm.get_status(disable_debug=True)
            cartesian = getattr(status, "cartesian", None)
            self._require_verified_orientation(cartesian)
            start_z = self._finite(getattr(cartesian, "z", None), "current Cartesian Z")
            travel_z = max(configured_travel_z, target_z, start_z)
            self._validate_raw_z_envelope(profile, travel_z)

            if start_z < travel_z:
                self._send_stage(arm, profile, workstation_id, "raw_raise", {"x_mm": target_x, "y_mm": target_y, "z_mm": travel_z}, format_absolute_move(z=travel_z, speed=numeric_speed))
            self._send_stage(arm, profile, workstation_id, "raw_xy", {"x_mm": target_x, "y_mm": target_y, "z_mm": travel_z}, format_absolute_move(x=target_x, y=target_y, z=travel_z, speed=numeric_speed))
            if travel_z > target_z:
                self._send_stage(arm, profile, workstation_id, "raw_lower", {"x_mm": target_x, "y_mm": target_y, "z_mm": target_z}, format_absolute_move(z=target_z, speed=numeric_speed))
        finally:
            _motion_dispatch_lock.release()

    def _safe_world_approach(
        self,
        profile: Mapping[str, Any],
        world_x_mm: object,
        world_y_mm: object,
        raw_z_mm: object,
        speed: object,
    ) -> None:
        """Approach a predicted world XY point without pump, conveyor, or descent.

        The sole permitted sequence is: raise to configured travel Z when
        needed, move XY at that Z, then lower only to the exact layer's
        recorded approach Z.  The arm must already hold the verified vertical
        orientation; this method never attempts to rotate or recover it.
        """
        workstation_id = self._validated_workstation(profile)
        numeric_world_x = self._finite(world_x_mm, "world X")
        numeric_world_y = self._finite(world_y_mm, "world Y")
        numeric_raw_z = self._finite(raw_z_mm, "raw Z")
        numeric_speed = self._validated_speed(profile, speed)
        layer = self._validated_height_layer(profile, numeric_raw_z)
        approach_z = self._finite(layer.get("approach_z_mm"), "approach Z")
        travel_z = self._finite(self._safety_settings(profile).get("travel_z_mm"), "travel Z")
        if travel_z < approach_z:
            raise MotionValidationError("travel Z must be at or above the selected approach Z")

        try:
            target_x, target_y = predict_robot_xy(layer["world_to_robot"], numeric_world_x, numeric_world_y)
        except (KeyError, TypeError, ValueError) as error:
            raise MotionValidationError("Selected height layer has no valid affine world-to-robot formula.") from error
        self._validate_raw_xy_envelope(profile, target_x, target_y)

        if not _motion_dispatch_lock.acquire(blocking=False):
            raise MotionLockedError("A motion is already active globally.")
        try:
            self._assert_not_latched(workstation_id)
            arm = self._connected_idle_arm(profile)
            status = arm.get_status(disable_debug=True)
            cartesian = getattr(status, "cartesian", None)
            self._require_verified_orientation(cartesian)
            start_z = self._finite(getattr(cartesian, "z", None), "current Cartesian Z")

            if start_z < travel_z:
                self._send_stage(arm, profile, workstation_id, "raise", {"x_mm": target_x, "y_mm": target_y, "z_mm": travel_z}, format_absolute_move(z=travel_z, speed=numeric_speed))
            self._send_stage(arm, profile, workstation_id, "xy", {"x_mm": target_x, "y_mm": target_y, "z_mm": travel_z}, format_absolute_move(x=target_x, y=target_y, z=travel_z, speed=numeric_speed))
            if travel_z > approach_z:
                self._send_stage(arm, profile, workstation_id, "lower", {"x_mm": target_x, "y_mm": target_y, "z_mm": approach_z}, format_absolute_move(z=approach_z, speed=numeric_speed))
        finally:
            _motion_dispatch_lock.release()

    def confirm_recovery(self, profile: Mapping[str, Any]) -> None:
        """Explicitly clear a fault latch only after a fresh Idle status read."""
        workstation_id = self._validated_workstation(profile)
        if not _motion_dispatch_lock.acquire(blocking=False):
            raise MotionLockedError("A motion is already active globally.")
        try:
            self._require_faulted_arm_recovery(profile)
            self._connected_idle_arm(profile)
            with _fault_latches_guard:
                global _fault_latch
                _fault_latch = None
            self._audit(profile, {"recovery": "Idle confirmed"}, "recovery", "recovery")
        except (MotionLockedError, MotionValidationError) as error:
            self._audit(profile, {"recovery": "Idle confirmation"}, "recovery", "rejected", error)
            raise
        finally:
            _motion_dispatch_lock.release()

    @staticmethod
    def _validated_workstation(profile: Mapping[str, Any]) -> str:
        if not isinstance(profile, Mapping):
            raise MotionValidationError("profile must be a mapping")
        status = None
        revision = profile.get("revision")
        if isinstance(revision, Mapping):
            status = revision.get("status")
        if status is None:
            status = profile.get("revision_status", profile.get("status"))
        if status != "validated":
            raise MotionLockedError("Only a validated revision can dispatch motion.")
        workstation_id = profile.get("workstation_id", profile.get("workstation"))
        if not isinstance(workstation_id, str) or not workstation_id.strip():
            raise MotionValidationError("profile must identify a workstation")
        return workstation_id

    @staticmethod
    def _finite(value: object, label: str) -> float:
        if not _is_finite_number(value):
            raise MotionValidationError(f"{label} must be a finite number")
        return float(value)

    @staticmethod
    def _safety_settings(profile: Mapping[str, Any]) -> Mapping[str, Any]:
        settings = profile.get("safety_settings")
        if not isinstance(settings, Mapping):
            raise MotionValidationError("profile safety_settings must be a mapping")
        return settings

    def _validated_speed(self, profile: Mapping[str, Any], speed: object) -> float:
        settings = self._safety_settings(profile)
        minimum = settings.get("minimum_speed")
        maximum = settings.get("maximum_speed")
        error = validate_speed(speed, minimum, maximum)
        if error is not None:
            raise MotionValidationError(f"speed {error}")
        return float(speed)

    @staticmethod
    def _joint_limits(profile: Mapping[str, Any]) -> dict[str, JointLimit]:
        raw_limits = profile.get("joint_limits")
        if not isinstance(raw_limits, Mapping):
            raise MotionValidationError("profile joint_limits must be a mapping")
        limits: dict[str, JointLimit] = {}
        for index in range(1, 7):
            key = f"J{index}"
            raw_limit = raw_limits.get(key)
            if isinstance(raw_limit, JointLimit):
                limits[key] = raw_limit
            elif isinstance(raw_limit, (list, tuple)) and len(raw_limit) == 2:
                limits[key] = JointLimit(raw_limit[0], raw_limit[1])
            elif isinstance(raw_limit, Mapping):
                limits[key] = JointLimit(raw_limit.get("minimum_deg"), raw_limit.get("maximum_deg"))
            else:
                raise MotionValidationError(f"profile is missing a valid limit for {key}")
        return limits

    def _validated_height_layer(self, profile: Mapping[str, Any], raw_z_mm: float) -> Mapping[str, Any]:
        layers = profile.get("height_layers")
        if not isinstance(layers, list):
            raise MotionLockedError("No validated height layer is selected for this raw Z.")
        for layer in layers:
            if not isinstance(layer, Mapping) or layer.get("raw_z_mm") != raw_z_mm:
                continue
            if layer.get("validated") is True and layer.get("measured") is True:
                return layer
        raise MotionLockedError("No validated height layer is selected for this raw Z.")

    def _validate_raw_xy_envelope(self, profile: Mapping[str, Any], target_x: float, target_y: float) -> None:
        envelope = self._safety_settings(profile).get("raw_xy_envelope")
        if not isinstance(envelope, Mapping):
            raise MotionLockedError("The immutable raw Cartesian XY envelope is not recorded for this profile.")
        minimum_x = self._finite(envelope.get("minimum_x_mm"), "raw Cartesian XY envelope minimum X")
        maximum_x = self._finite(envelope.get("maximum_x_mm"), "raw Cartesian XY envelope maximum X")
        minimum_y = self._finite(envelope.get("minimum_y_mm"), "raw Cartesian XY envelope minimum Y")
        maximum_y = self._finite(envelope.get("maximum_y_mm"), "raw Cartesian XY envelope maximum Y")
        if minimum_x > maximum_x or minimum_y > maximum_y:
            raise MotionValidationError("raw Cartesian XY envelope bounds are invalid")
        if not minimum_x <= target_x <= maximum_x or not minimum_y <= target_y <= maximum_y:
            raise MotionValidationError("target is outside the immutable raw Cartesian XY envelope")

    def _validate_raw_z_envelope(self, profile: Mapping[str, Any], target_z: float) -> None:
        envelope = self._safety_settings(profile).get("raw_z_envelope")
        if not isinstance(envelope, Mapping):
            raise MotionLockedError("The immutable raw Cartesian Z envelope is not recorded for this profile.")
        minimum_z = self._finite(envelope.get("minimum_z_mm"), "raw Cartesian Z envelope minimum Z")
        maximum_z = self._finite(envelope.get("maximum_z_mm"), "raw Cartesian Z envelope maximum Z")
        if minimum_z > maximum_z:
            raise MotionValidationError("raw Cartesian Z envelope bounds are invalid")
        if not minimum_z <= target_z <= maximum_z:
            raise MotionValidationError("target is outside the immutable raw Cartesian Z envelope")

    def _send_stage(
        self, arm: Any, profile: Mapping[str, Any], workstation_id: str, stage: str, target: Mapping[str, float], command: str
    ) -> None:
        try:
            arm.send_msg(command, wait_ok=True, wait_idle=True)
        except Exception as error:
            self._latch(workstation_id, self._arm_id(profile), str(error))
            self._audit(profile, target, stage, "error", error)
            raise
        self._audit(profile, target, stage, "command")

    @staticmethod
    def _assert_not_latched(workstation_id: str) -> None:
        with _fault_latches_guard:
            latch = _fault_latch
        if latch is not None:
            raise MotionLockedError("All motion is latched after an SDK failure; explicitly confirm Idle recovery on the faulted arm before retrying.")

    @staticmethod
    def _latch(workstation_id: str, arm_id: str | None, reason: str) -> None:
        with _fault_latches_guard:
            global _fault_latch
            _fault_latch = (workstation_id, arm_id, reason)

    @staticmethod
    def _arm_id(profile: Mapping[str, Any]) -> str | None:
        arm_id = profile.get("arm_id")
        return arm_id if isinstance(arm_id, str) else None

    @staticmethod
    def _require_faulted_arm_recovery(profile: Mapping[str, Any]) -> None:
        workstation_id = profile.get("workstation_id", profile.get("workstation"))
        arm_id = MotionService._arm_id(profile)
        with _fault_latches_guard:
            latch = _fault_latch
        if latch is not None and (workstation_id, arm_id) != latch[:2]:
            raise MotionLockedError("Only the faulted arm may confirm Idle recovery and clear the global motion latch.")

    def _audit(
        self, profile: Mapping[str, Any], target: Mapping[str, Any] | Any, stage: str, event: str, error: Exception | None = None
    ) -> None:
        revision = profile.get("revision") if isinstance(profile, Mapping) else None
        revision_id = revision.get("id", revision.get("revision_id")) if isinstance(revision, Mapping) else revision
        record = {
            "event": event,
            "workstation": profile.get("workstation_id", profile.get("workstation")) if isinstance(profile, Mapping) else None,
            "arm": profile.get("arm_id") if isinstance(profile, Mapping) else None,
            "revision": revision_id,
            "target": dict(target) if isinstance(target, Mapping) else target,
            "stage": stage,
        }
        if error is not None:
            record["error"] = str(error)
        self.audit_events.append(record)
        if self._audit_sink is not None:
            self._audit_sink(dict(record))

    def _connected_idle_arm(self, profile: Mapping[str, Any]) -> Any:
        arm = self._arm_factory(profile)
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

    @staticmethod
    def _require_verified_orientation(cartesian: Any) -> None:
        if cartesian is None:
            raise MotionLockedError("Current Cartesian orientation is unavailable.")
        for axis in ("a", "b", "c"):
            value = getattr(cartesian, axis, None)
            if not _is_finite_number(value) or abs(float(value)) > ORIENTATION_TOLERANCE_DEG:
                raise MotionLockedError("Current orientation is not the verified fixed vertical orientation.")
