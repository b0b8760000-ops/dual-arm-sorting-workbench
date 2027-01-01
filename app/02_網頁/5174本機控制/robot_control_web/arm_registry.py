"""Physical controller slots and their independent web calibration data."""

from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path


ARM_IDS = ("right", "left")
MIGRATION_MARKER = "MIGRATED_FROM.txt"
RIGHT_WEB_FILES = {
    "teaching_points.json": "right_arm_web_teaching_points.json",
    "world_to_robot_affine.json": "right_arm_web_world_to_robot_affine.json",
    "box_poses.json": "right_arm_web_box_poses.json",
    "vertical_workspace.json": "right_arm_web_vertical_workspace.json",
}

RIGHT_JOINT_LIMITS = {
    "J1": (-110.0, 160.0), "J2": (-35.0, 70.0), "J3": (-120.0, 60.0),
    "J4": (-180.0, 145.0), "J5": (-200.0, 30.0), "J6": (-360.0, 360.0),
}


@dataclass(frozen=True)
class ArmProfile:
    arm_id: str
    label: str
    data_dir: Path
    cartesian_limits: dict[str, tuple[float, float]]
    joint_limits: dict[str, tuple[float, float]]
    speed_limits: tuple[float, float]
    max_increment: float
    lanes: tuple[str, ...]
    workspace_verified: bool

    def source_file(self, filename: str) -> Path:
        if self.arm_id == "right" and not (self.data_dir / MIGRATION_MARKER).is_file():
            return self.data_dir.parent.parent / RIGHT_WEB_FILES[filename]
        return self.data_dir / filename


def arm_profiles(project_root: Path, right_cartesian_limits: dict[str, tuple[float, float]]) -> dict[str, ArmProfile]:
    directory = project_root / "arms"
    return {
        "right": ArmProfile("right", "右手臂", directory / "right", right_cartesian_limits,
                            RIGHT_JOINT_LIMITS, (1.0, 100.0), 20.0, ("L3", "L4"), True),
        "left": ArmProfile("left", "左手臂", directory / "left", deepcopy(right_cartesian_limits),
                           deepcopy(RIGHT_JOINT_LIMITS), (1.0, 100.0), 20.0, ("L2", "L1"), False),
    }
