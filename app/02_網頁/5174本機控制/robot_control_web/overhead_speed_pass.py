"""Bounded whole-object passes and calibrated, per-pass speed quality."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from statistics import median

from .overhead_measurement import world_measurement


class PassRecorder:
    """Retain a few complete tracks without changing cargo counting."""

    def __init__(self, *, max_seconds=30.0, max_completed=5, max_gap_seconds=0.8):
        self.max_seconds = max_seconds
        self.max_completed = max_completed
        self.max_gap_seconds = max_gap_seconds
        self.active = {}
        self.completed = []

    def update(self, tracked, captured_at, sequence):
        seen = set()
        for item in tracked:
            track_id = item["track_id"]
            if track_id in seen:
                continue
            seen.add(track_id)
            state = self.active.get(track_id)
            if state is None:
                state = {
                    "track_id": track_id,
                    "class_name": item["class_name"],
                    "started_at_utc": datetime.now(timezone.utc).isoformat(),
                    "samples": [],
                    "too_long": False,
                    "interrupted": False,
                    "first_seen": captured_at,
                    "last_seen": captured_at,
                }
                self.active[track_id] = state
            state["last_seen"] = captured_at
            if captured_at - state["first_seen"] > self.max_seconds:
                state["too_long"] = True
            elif not state["too_long"]:
                state["samples"].append([sequence, captured_at, item["pixel_x"], item["pixel_y"]])
        for track_id, state in list(self.active.items()):
            if track_id not in seen and captured_at - state["last_seen"] > self.max_gap_seconds:
                self._complete(track_id)

    def _complete(self, track_id):
        state = self.active.pop(track_id)
        self.completed.append({key: value for key, value in state.items()
                               if key not in ("first_seen", "last_seen")})
        del self.completed[:-self.max_completed]

    def finish(self):
        for track_id in list(self.active):
            self.active[track_id]["interrupted"] = True
            self._complete(track_id)


def summarize_speed_pass(matrix, pass_record):
    """Project a single track and summarize its rolling speed estimates.

    Frame estimates overlap by design; they are observations of one pass, not
    independent trials. Independent trials are separate completed track IDs.
    """
    samples = pass_record.get("samples") or []
    if not isinstance(samples, list):
        samples = []
    result = {
        "track_id": pass_record.get("track_id"),
        "class_name": pass_record.get("class_name"),
        "started_at_utc": pass_record.get("started_at_utc"),
        "frame_count": len(samples),
        "speed_sample_count": 0,
        "status": "unusable",
        "reason": None,
        "duration_s": None,
        "max_gap_s": None,
        "speed_mm_s": None,
        "vx_mm_s": None,
        "vy_mm_s": None,
        "speed_range_mm_s": None,
    }

    def reject(reason):
        result["reason"] = reason
        return result

    if pass_record.get("too_long"):
        return reject("too_long")
    if pass_record.get("interrupted"):
        return reject("interrupted")
    if len(samples) < 4:
        return reject("too_few_frames")
    try:
        values = [(int(row[0]), float(row[1]), float(row[2]), float(row[3])) for row in samples]
    except (TypeError, ValueError, IndexError):
        return reject("invalid_samples")
    if not all(math.isfinite(value) for row in values for value in row):
        return reject("invalid_samples")
    if any(current[0] <= previous[0] or current[1] <= previous[1]
           for previous, current in zip(values, values[1:])):
        return reject("non_monotonic")
    duration = values[-1][1] - values[0][1]
    result["duration_s"] = round(duration, 3)
    if duration < 0.2:
        return reject("too_short")
    gaps = [current[1] - previous[1] for previous, current in zip(values, values[1:])]
    max_gap = max(gaps)
    result["max_gap_s"] = round(max_gap, 3)
    if max_gap > max(0.25, 3 * median(gaps)):
        return reject("frame_gap")
    speeds, vxs, vys = [], [], []
    for index, (_, _, x, y) in enumerate(values):
        history = [[time, px, py] for _, time, px, py in values[max(0, index - 11):index + 1]]
        try:
            world = world_measurement(matrix, {"pixel_x": x, "pixel_y": y,
                                                "recent_positions": history})
        except (ArithmeticError, KeyError, TypeError, ValueError):
            return reject("projection_invalid")
        velocity = world["velocity_mm_s"]
        if velocity is not None:
            speeds.append(velocity["speed"])
            vxs.append(velocity["x"])
            vys.append(velocity["y"])
    if not speeds:
        return reject("too_few_speed_samples")
    result.update({
        "speed_sample_count": len(speeds),
        "status": "ready", "reason": None,
        "speed_mm_s": round(median(speeds), 2),
        "vx_mm_s": round(median(vxs), 2),
        "vy_mm_s": round(median(vys), 2),
        "speed_range_mm_s": round(max(speeds) - min(speeds), 2),
    })
    return result
