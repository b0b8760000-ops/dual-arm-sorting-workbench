"""Record the status polling already performed by a single homing request."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import math
import re
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger(__name__)
ANGLE_FRAME = re.compile(r"<[^<>,]+,Angle\(ABCDXYZ\):([^<>]*?),Cartesian coordinate")
SDK_ANGLE_NAMES = ("x", "y", "z", "a", "b", "c", "d")


def _finite_values(values):
    try:
        numbers = [float(value) for value in values]
    except (TypeError, ValueError, OverflowError):
        return None
    return numbers if all(math.isfinite(value) for value in numbers) else None


class HomingCapture:
    def __init__(self, directory: Path, operation: str, clock):
        self.directory = directory
        self.operation = operation
        self.clock = clock
        self.start_tick = clock()
        self.started_at = datetime.now(timezone.utc)
        self.phase = "before_home"
        self.commands = []
        self.samples = []
        self.summary = None

    def _elapsed_ms(self):
        return round((self.clock() - self.start_tick) * 1000, 3)

    def command(self, command):
        self.commands.append({"elapsed_ms": self._elapsed_ms(), "command": command})
        if command == "$H":
            self.phase = "homing"
        elif command == "M20":
            self.phase = "after_home"

    def observe(self, raw, status):
        elapsed_ms = self._elapsed_ms()
        frame = ANGLE_FRAME.search(raw) if isinstance(raw, str) else None
        fields = frame.group(1).split(",") if frame else []
        sdk_angles = getattr(status, "angle", None)
        sdk_values = _finite_values(getattr(sdk_angles, name, None) for name in SDK_ANGLE_NAMES)
        state = getattr(status, "state", None)
        self.samples.append({
            "elapsed_ms": elapsed_ms,
            "phase": self.phase,
            "controller_state": state if isinstance(state, str) else None,
            "raw_reply": raw if isinstance(raw, str) else None,
            "raw_angle_fields": _finite_values(fields) if len(fields) == 7 else None,
            "sdk_angle_fields": dict(zip(SDK_ANGLE_NAMES, sdk_values)) if sdk_values else None,
        })

    def save(self, outcome, error=None):
        motion_frames = [
            sample["raw_angle_fields"] for sample in self.samples
            if sample["phase"] == "homing"
            and (sample["controller_state"] or "").lower() in {"home", "homing", "run", "busy", "resetting"}
            and sample["raw_angle_fields"] is not None
        ]
        stats = {
            "sample_count": len(self.samples),
            "home_angle_frames": len(motion_frames),
            "distinct_home_angle_frames": len({tuple(angles) for angles in motion_frames}),
        }
        filename = f"homing-{self.started_at:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}.json"
        dest = self.directory / filename
        pending = dest.with_suffix(".tmp")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            report = {
                "schema": "mirobot-homing-capture-v1",
                "operation": self.operation,
                "started_at_utc": self.started_at.isoformat(),
                "duration_ms": self._elapsed_ms(),
                "outcome": outcome,
                "error": error,
                "raw_angle_fields_order": "As transmitted by the controller; verify channel mapping before replay.",
                "sdk_angle_fields_order": "Named by the installed SDK.",
                **stats,
                "commands": self.commands,
                "samples": self.samples,
            }
            pending.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            pending.replace(dest)
        except (OSError, TypeError, ValueError):
            logger.warning("Could not save the homing capture", exc_info=True)
            self.summary = {**stats, "error": "無法儲存回 H 紀錄，請查看後端日誌。"}
        else:
            self.summary = {**stats, "file": filename}
