"""Pure validation contracts for robot-control requests.

This module intentionally has no camera, serial, or robot SDK imports.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from numbers import Real
from typing import Mapping, Sequence
from types import MappingProxyType


def _is_finite_number(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _format_number(value: float) -> str:
    return f"{value:g}"


@dataclass(frozen=True)
class JointLimit:
    minimum_deg: float
    maximum_deg: float

    def __post_init__(self) -> None:
        if not _is_finite_number(self.minimum_deg) or not _is_finite_number(self.maximum_deg):
            raise ValueError("joint limits must be finite numbers")
        if self.minimum_deg > self.maximum_deg:
            raise ValueError("minimum joint limit cannot exceed maximum joint limit")

    def contains(self, value: float) -> bool:
        return (
            _is_finite_number(value)
            and _is_finite_number(self.minimum_deg)
            and _is_finite_number(self.maximum_deg)
            and self.minimum_deg <= value <= self.maximum_deg
        )


@dataclass(frozen=True)
class AxisMapping:
    axes: Mapping[str, tuple[str, int]]

    def __post_init__(self) -> None:
        if not isinstance(self.axes, Mapping):
            raise ValueError("axis mapping must be a mapping")

        validated: dict[str, tuple[str, int]] = {}
        for world_axis, entry in self.axes.items():
            if not isinstance(world_axis, str) or world_axis not in {"X", "Y", "Z"}:
                raise ValueError("world axis must be X, Y, or Z")
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise ValueError("axis mapping entry must contain robot axis and sign")

            robot_axis, sign = entry
            if not isinstance(robot_axis, str) or robot_axis not in {"X", "Y", "Z"}:
                raise ValueError("robot axis must be X, Y, or Z")
            if isinstance(sign, bool) or sign not in {-1, 1}:
                raise ValueError("axis mapping sign must be -1 or 1")
            validated[world_axis] = (robot_axis, sign)

        object.__setattr__(self, "axes", MappingProxyType(validated))

    def map_world_increment(self, axis: str, amount: float) -> tuple[str, float]:
        if not _is_finite_number(amount):
            raise ValueError("world increment must be a finite number")

        axis_key = axis.upper() if isinstance(axis, str) else ""
        entry = self.axes.get(axis_key)
        if entry is None:
            raise ValueError(f"unknown world axis: {axis!r}")
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError(f"malformed mapping for world axis {axis_key}")

        robot_axis, sign = entry
        return robot_axis, float(amount) * sign


def validate_joint_pose(
    pose: Mapping[str, object],
    limits: Mapping[str, JointLimit],
    required_joints: Sequence[str],
) -> dict[str, str]:
    """Return all pose validation errors without changing any requested target."""
    errors: dict[str, str] = {}
    required = set(required_joints)

    for joint in pose:
        if joint not in required:
            errors[joint] = "is not a supported joint"

    for joint in required_joints:
        if joint not in limits:
            raise ValueError(f"missing joint limit for {joint}")
        if joint not in pose:
            errors[joint] = "is required"
            continue

        value = pose[joint]
        if not _is_finite_number(value):
            errors[joint] = "must be a finite number"
            continue

        limit = limits[joint]
        if not limit.contains(value):
            errors[joint] = (
                f"must be between {_format_number(limit.minimum_deg)} and "
                f"{_format_number(limit.maximum_deg)} degrees"
            )

    return errors


def validate_speed(value: object, minimum: float, maximum: float) -> str | None:
    """Validate a requested speed; returns an error rather than clamping it."""
    if not _is_finite_number(value):
        return "must be a finite number"
    if not _is_finite_number(minimum) or not _is_finite_number(maximum):
        raise ValueError("speed limits must be finite numbers")
    if minimum > maximum:
        raise ValueError("minimum speed cannot exceed maximum speed")
    if not minimum <= value <= maximum:
        return f"must be between {_format_number(minimum)} and {_format_number(maximum)}"
    return None


@dataclass(frozen=True)
class HeightLayer:
    raw_z_mm: float
    validated: bool = False
    approach_z_mm: float | None = None

    def is_usable(self) -> bool:
        """A layer is usable only after validation and finite recorded heights."""
        return (
            self.validated
            and _is_finite_number(self.raw_z_mm)
            and _is_finite_number(self.approach_z_mm)
        )
