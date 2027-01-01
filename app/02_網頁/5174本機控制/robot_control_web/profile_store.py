"""Revisioned, copy-safe JSON storage for individual workcell arms.

Profiles are deliberately filesystem-only so callers can inspect and back up a
single arm without sharing calibration data with another arm.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Mapping

from .contracts import HeightLayer


_PROFILE_FILES = (
    "axis_mapping",
    "teaching_points",
    "world_to_robot",
    "height_layers",
    "joint_limits",
    "safety_settings",
    "named_joint_poses",
    "camera_calibrations",
)
_STATUS_VALUES = frozenset({"draft", "validated", "disabled"})


class ProfileStore:
    """Store revisioned profiles below a caller-selected root directory."""

    def __init__(self, root: str | Path, *, project_root: str | Path | None = None) -> None:
        self.root = Path(root)
        self.project_root = Path(project_root) if project_root is not None else None

    def create_revision(
        self, workcell: str, arm: str, profile: Mapping[str, Any], revision: str | None = None
    ) -> str:
        """Create an immutable draft revision and return its identifier."""
        self._validate_profile(profile)
        arm_path = self._arm_path(workcell, arm)
        revision_id = self._next_revision_id(arm_path) if revision is None else self._identifier(revision, "revision")
        revisions_path = arm_path / "revisions"
        revision_path = revisions_path / revision_id
        if revision_path.exists():
            raise ValueError(f"revision already exists: {revision_id}")

        revisions_path.mkdir(parents=True, exist_ok=True)
        staging_path = Path(tempfile.mkdtemp(prefix=f".{revision_id}.", dir=revisions_path))
        try:
            self._write_json(staging_path / "metadata.json", {"revision": revision_id, "status": "draft"})
            for name in _PROFILE_FILES:
                if name in profile:
                    self._write_json(staging_path / f"{name}.json", profile[name])
            # Metadata must exist before publishing the revision.  Otherwise a
            # metadata-write failure could report an error after a usable
            # revision has already appeared on disk.
            self._ensure_arm_metadata(arm_path)
            os.replace(staging_path, revision_path)
        except BaseException:
            shutil.rmtree(staging_path, ignore_errors=True)
            raise
        return revision_id

    def read_revision(self, workcell: str, arm: str, revision: str) -> dict[str, Any]:
        """Return the stored JSON sections for one exact arm revision."""
        revision_path = self._revision_path(workcell, arm, revision)
        if not revision_path.is_dir():
            raise KeyError(f"unknown revision: {revision}")
        result: dict[str, Any] = {}
        for name in _PROFILE_FILES:
            path = revision_path / f"{name}.json"
            if path.is_file():
                result[name] = self._read_json(path)
        return result

    def revision_metadata(self, workcell: str, arm: str, revision: str) -> dict[str, Any]:
        path = self._revision_path(workcell, arm, revision) / "metadata.json"
        if not path.is_file():
            raise KeyError(f"unknown revision: {revision}")
        return self._read_json(path)

    def arm_metadata(self, workcell: str, arm: str) -> dict[str, Any]:
        arm_path = self._arm_path(workcell, arm)
        path = arm_path / "metadata.json"
        if not path.is_file():
            raise KeyError(f"unknown arm: {arm}")
        return self._read_json(path)

    def set_revision_status(self, workcell: str, arm: str, revision: str, status: str) -> None:
        """Transition a revision to draft, validated, or disabled."""
        if status not in _STATUS_VALUES:
            raise ValueError("status must be draft, validated, or disabled")
        metadata = self.revision_metadata(workcell, arm, revision)
        if status != "validated":
            arm_metadata = self.arm_metadata(workcell, arm)
            if arm_metadata.get("active_revision") == revision:
                arm_metadata["active_revision"] = None
                self._write_json(self._arm_path(workcell, arm) / "metadata.json", arm_metadata)
        # Clear active_revision first.  If this second write fails, the safe
        # intermediate state is a validated but inactive revision, never an
        # active revision whose status has already been downgraded.
        metadata["status"] = status
        self._write_json(self._revision_path(workcell, arm, revision) / "metadata.json", metadata)

    def activate_revision(self, workcell: str, arm: str, revision: str) -> None:
        """Set an arm's active revision only after it has been validated."""
        if self.revision_metadata(workcell, arm, revision).get("status") != "validated":
            raise ValueError("only validated revisions can be active")
        arm_path = self._arm_path(workcell, arm)
        metadata = self.arm_metadata(workcell, arm)
        metadata["active_revision"] = self._identifier(revision, "revision")
        self._write_json(arm_path / "metadata.json", metadata)

    def height_layer(
        self, workcell: str, arm: str, revision: str, raw_z_mm: float
    ) -> dict[str, Any] | None:
        """Return only an exact, validated, measured height layer.

        No nearest-height fallback or interpolation is permitted: a different
        raw Z is unmeasured and must remain locked.
        """
        if not self._finite_number(raw_z_mm):
            raise ValueError("raw Z must be a finite number")
        layers = self.read_revision(workcell, arm, revision).get("height_layers", [])
        if not isinstance(layers, list):
            raise ValueError("height_layers must be a list")
        for layer in layers:
            if not isinstance(layer, dict) or layer.get("raw_z_mm") != raw_z_mm:
                continue
            if layer.get("validated") is not True or not self._has_measured_transform(layer):
                continue
            contract = HeightLayer(
                raw_z_mm=layer.get("raw_z_mm"),
                approach_z_mm=layer.get("approach_z_mm"),
                validated=True,
            )
            if contract.is_usable():
                return json.loads(json.dumps(layer))
        return None

    def import_root_right_arm(
        self,
        workcell: str,
        arm: str,
        teaching_points_source: str | Path | None = None,
        world_to_robot_source: str | Path | None = None,
    ) -> str:
        """Copy current root right-arm JSON into a new draft revision.

        Source files are read only.  Parsing and re-serializing the profile
        never writes, moves, or deletes either source file.
        """
        if teaching_points_source is None or world_to_robot_source is None:
            if teaching_points_source is not None or world_to_robot_source is not None:
                raise ValueError("both import source paths are required")
            if self.project_root is None:
                raise ValueError("project_root or explicit import source paths are required")
            teaching_points_source = self.project_root / "right_arm_teaching_points.json"
            world_to_robot_source = self.project_root / "right_arm_world_to_robot_affine.json"
        teaching_points = self._read_json(Path(teaching_points_source))
        world_to_robot = self._read_json(Path(world_to_robot_source))
        return self.create_revision(
            workcell,
            arm,
            {"teaching_points": teaching_points, "world_to_robot": world_to_robot},
        )

    # A descriptive alias for callers that use the import operation as a migration.
    import_right_arm_json = import_root_right_arm

    def _arm_path(self, workcell: str, arm: str) -> Path:
        return self.root / "workcell_profiles" / self._identifier(workcell, "workcell") / "arms" / self._identifier(arm, "arm")

    def _revision_path(self, workcell: str, arm: str, revision: str) -> Path:
        return self._arm_path(workcell, arm) / "revisions" / self._identifier(revision, "revision")

    @staticmethod
    def _identifier(value: str, label: str) -> str:
        if not isinstance(value, str) or not value or value in {".", ".."} or any(c in value for c in "\\\\/"):
            raise ValueError(f"{label} must be a non-empty path-safe identifier")
        return value

    def _next_revision_id(self, arm_path: Path) -> str:
        revisions = arm_path / "revisions"
        if not revisions.exists():
            return "1"
        used = {path.name for path in revisions.iterdir() if path.is_dir()}
        candidate = 1
        while str(candidate) in used:
            candidate += 1
        return str(candidate)

    def _ensure_arm_metadata(self, arm_path: Path) -> None:
        path = arm_path / "metadata.json"
        if not path.exists():
            self._write_json(path, {"active_revision": None})

    @staticmethod
    def _finite_number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    @staticmethod
    def _has_measured_transform(layer: Mapping[str, Any]) -> bool:
        """Require an explicit measurement marker; formulas alone are insufficient."""
        if layer.get("measured") is not True:
            return False
        transform = layer.get("world_to_robot")
        if transform is None:
            return True
        if not isinstance(transform, Mapping) or not transform:
            return False
        formula = transform.get("formula")
        return isinstance(formula, Mapping) and bool(formula)

    def _validate_profile(self, profile: Mapping[str, Any]) -> None:
        if not isinstance(profile, Mapping):
            raise ValueError("profile must be a mapping")
        unknown = set(profile).difference(_PROFILE_FILES)
        if unknown:
            raise ValueError(f"unsupported profile sections: {', '.join(sorted(unknown))}")
        # Round-trip now so unserializable content cannot leave a partial revision.
        try:
            json.dumps(profile, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("profile must contain JSON-compatible finite values") from error

    @staticmethod
    def _read_json(path: Path) -> Any:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream)

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
        except BaseException:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
