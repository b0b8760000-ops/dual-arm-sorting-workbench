"""Belt-speed trials and right-arm motion timing for dynamic picking.

The page "11 動作計時" uses this module to:

* collect several independent belt-speed trials (camera passes from 08, or a
  stopwatch distance/time pair) and summarize them;
* time real right-arm moves (descend, lane change, full pick cycle) a few
  times in a row, so the dynamic-picking program can plan when to start
  moving;
* write the measured numbers into 08_動態吸取/config.json when asked.

Every arm move goes through the same SDK call the other temporary pages use
(``send_msg(..., wait_ok=True, wait_idle=True)``), so the measured time is the
time the controller really needs, including communication and acceleration.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from statistics import mean, median, stdev
import threading
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

TIMING_FILE = "dynamic_timing_measurements.json"
MAX_REPEATS = 20
MAX_BELT_TRIALS = 50
MAX_ARM_RUNS = 30
KINDS = ("descend", "lane_change", "cycle")
KIND_LABELS = {"descend": "下降／上升", "lane_change": "換道", "cycle": "完整一圈"}


# ---------------------------------------------------------------- statistics
def summarize(values: list[float]) -> dict[str, Any] | None:
    numbers = [float(value) for value in values if isinstance(value, (int, float)) and math.isfinite(value)]
    if not numbers:
        return None
    return {
        "count": len(numbers),
        "mean": round(mean(numbers), 3),
        "median": round(median(numbers), 3),
        "min": round(min(numbers), 3),
        "max": round(max(numbers), 3),
        "std": round(stdev(numbers), 3) if len(numbers) >= 2 else None,
    }


def belt_summary(trials: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    summary = summarize([row.get("speed_mm_s") for row in trials])
    if summary and summary["std"] is not None and summary["mean"] > 0:
        summary["cv_percent"] = round(summary["std"] / summary["mean"] * 100, 2)
    return summary


def arm_summary(runs: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Pool segment durations of all completed runs, per kind and segment."""
    pooled: dict[str, dict[str, list[float]]] = {}
    speeds: dict[str, set] = {}
    for run in runs:
        if run.get("status") != "done":
            continue
        kind = run.get("kind")
        for repeat in run.get("repeats", []):
            for name, seconds in repeat.get("segments", {}).items():
                pooled.setdefault(kind, {}).setdefault(name, []).append(seconds)
        speeds.setdefault(kind, set()).add(run.get("speed_mm_s"))
    return {kind: {"segments": {name: summarize(values) for name, values in segments.items()},
                   "speeds_mm_s": sorted(speed for speed in speeds.get(kind, set()) if speed is not None)}
            for kind, segments in pooled.items()}


def suggestions(belt: dict[str, Any] | None, arms: Mapping[str, Any]) -> dict[str, Any]:
    """Numbers for 08_動態吸取/config.json, each with where it came from."""
    result: dict[str, Any] = {}
    if belt:
        result["belt_speed_mm_s"] = {"value": round(belt["mean"], 2),
                                     "source": f"{belt['count']} 趟帶速平均"}
    descend = arms.get("descend", {}).get("segments", {}).get("下降")
    if descend:
        result["lead_time_s"] = {"value": round(descend["median"], 2),
                                 "source": f"下降時間中位數（{descend['count']} 次）；只是初估，仍要空跑校正"}
    lane = arms.get("lane_change", {}).get("segments", {})
    lane_values = [row for name, row in lane.items() if row and name.startswith("換道")]
    if lane_values:
        worst = max(lane_values, key=lambda row: row["median"])
        result["lateral_move_s"] = {"value": round(worst["median"], 2),
                                    "source": "兩個方向換道中位數取較慢者"}
    cycle = arms.get("cycle", {}).get("segments", {}).get("整圈")
    if cycle:
        result["cycle_s"] = {"value": round(cycle["median"], 2),
                             "source": f"完整一圈中位數（{cycle['count']} 次）"}
        if belt:
            result["min_spacing_mm"] = {"value": round(cycle["median"] * belt["mean"], 1),
                                        "source": "同一支手臂兩件瑕疵品至少要相隔的距離 = 一圈時間 × 帶速"}
    return result


# ----------------------------------------------------------------- storage
MIN_BELT_PASS_S = 3.0
MIN_BELT_PASS_FRAMES = 15


def belt_pass_problem(row: Mapping[str, Any]) -> str:
    """A belt-speed pass must be one whole item run, not a short piece of a split track."""
    if row.get("status") != "ready":
        return "這一趟的品質不足，不能當作帶速。"
    duration, frames = row.get("duration_s") or 0, row.get("frame_count") or 0
    if duration < MIN_BELT_PASS_S or frames < MIN_BELT_PASS_FRAMES:
        return (f"這一趟太短（{duration:.2f} 秒、{frames} 影格），通常是同一件被切成兩段的小段；"
                f"要 {MIN_BELT_PASS_S:g} 秒、{MIN_BELT_PASS_FRAMES} 影格以上才能當作帶速。")
    return ""


class TimingStore:
    def __init__(self, root: Path):
        self.path = Path(root) / TIMING_FILE
        self.lock = threading.RLock()

    def read(self) -> dict[str, Any]:
        with self.lock:
            if not self.path.exists():
                return {"belt_trials": [], "arm_runs": [], "last_points": None}
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(f"{TIMING_FILE} must contain a JSON object.")
            payload.setdefault("belt_trials", [])
            payload.setdefault("arm_runs", [])
            payload.setdefault("last_points", None)
            return payload

    def write(self, payload: Mapping[str, Any]) -> None:
        with self.lock:
            temporary = self.path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            temporary.replace(self.path)

    def update(self, change: Callable[[dict[str, Any]], Any]) -> Any:
        with self.lock:
            payload = self.read()
            result = change(payload)
            self.write(payload)
            return result


# ----------------------------------------------------------- arm motion plan
def _number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必須是數字。")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 必須是數字。") from None
    if not math.isfinite(number):
        raise ValueError(f"{label} 必須是數字。")
    return number


def validate_points(kind: str, points: Mapping[str, Any], limits: Mapping[str, tuple[float, float]]) -> dict[str, Any]:
    """Check the taught points for one measurement kind; return clean numbers."""
    if kind not in KINDS:
        raise ValueError("kind 必須是 descend、lane_change 或 cycle。")
    if not isinstance(points, Mapping):
        raise ValueError("points 必須是物件。")

    def inside(value: float, axis: str, label: str) -> float:
        low, high = limits[axis]
        if not low <= value <= high:
            raise ValueError(f"{label} = {value:g} 超出 03 頁允許範圍 {low:g}～{high:g}。")
        return value

    def xy(name: str, label: str) -> dict[str, float]:
        source = points.get(name)
        if not isinstance(source, Mapping):
            raise ValueError(f"請填寫{label}的 X、Y。")
        return {"x": inside(_number(source.get("x"), f"{label} X"), "x", f"{label} X"),
                "y": inside(_number(source.get("y"), f"{label} Y"), "y", f"{label} Y")}

    def height(name: str, label: str) -> float:
        return inside(_number(points.get(name), label), "z", label)

    clean: dict[str, Any] = {"lane_a": xy("lane_a", "等待點 A（內側道）"),
                             "hover_z": height("hover_z", "等待高度"),
                             "safe_z": height("safe_z", "安全高度")}
    if not clean["hover_z"] <= clean["safe_z"]:
        raise ValueError("等待高度不能高於安全高度。")
    if kind in ("descend", "cycle"):
        clean["pick_z"] = height("pick_z", "吸取高度")
        if not clean["pick_z"] < clean["hover_z"]:
            raise ValueError("吸取高度必須低於等待高度。")
    if kind == "lane_change":
        clean["lane_b"] = xy("lane_b", "等待點 B（外側道）")
        mode = points.get("lateral_mode", "safe")
        if mode not in ("safe", "hover"):
            raise ValueError("換道方式必須是 safe 或 hover。")
        clean["lateral_mode"] = mode
    if kind == "cycle":
        clean["box"] = xy("box", "收集盒上方")
        clean["release_z"] = height("release_z", "放開高度")
        if not clean["release_z"] <= clean["safe_z"]:
            raise ValueError("放開高度不能高於安全高度。")
        dwell = _number(points.get("dwell_s", 0.3), "吸住停留秒數")
        if not 0 <= dwell <= 3:
            raise ValueError("吸住停留秒數要在 0～3 秒之間。")
        clean["dwell_s"] = dwell
        clean["use_pump"] = points.get("use_pump", True) is True
    return clean


def _move(label: str, x: float, y: float, z: float) -> tuple:
    return ("move", label, x, y, z)


def setup_steps(points: Mapping[str, Any], current: Mapping[str, float]) -> list[tuple]:
    """From wherever the arm is: never go down before reaching A at a safe height."""
    ax, ay = points["lane_a"]["x"], points["lane_a"]["y"]
    travel_z = max(float(current["z"]), points["safe_z"])
    steps = []
    if current["z"] < travel_z - 0.5:
        steps.append(_move("先往上升到安全高度", current["x"], current["y"], travel_z))
    steps.append(_move("移到等待點 A 上方", ax, ay, travel_z))
    if travel_z > points["safe_z"] + 0.5:
        steps.append(_move("降到安全高度", ax, ay, points["safe_z"]))
    steps.append(_move("降到等待高度", ax, ay, points["hover_z"]))
    return steps


def repeat_segments(kind: str, points: Mapping[str, Any]) -> list[tuple[str, list[tuple]]]:
    """One repeat = timed segments. Every repeat starts and ends at A, hover height."""
    ax, ay = points["lane_a"]["x"], points["lane_a"]["y"]
    hover, safe = points["hover_z"], points["safe_z"]
    if kind == "descend":
        return [("下降", [_move("下降到吸取高度", ax, ay, points["pick_z"])]),
                ("上升", [_move("回到等待高度", ax, ay, hover)])]
    if kind == "lane_change":
        bx, by = points["lane_b"]["x"], points["lane_b"]["y"]
        if points["lateral_mode"] == "hover":
            return [("換道 A→B", [_move("在等待高度橫移到 B", bx, by, hover)]),
                    ("換道 B→A", [_move("在等待高度橫移回 A", ax, ay, hover)])]
        return [("換道 A→B", [_move("升到安全高度", ax, ay, safe), _move("橫移到 B", bx, by, safe),
                              _move("降到 B 等待高度", bx, by, hover)]),
                ("換道 B→A", [_move("升到安全高度", bx, by, safe), _move("橫移回 A", ax, ay, safe),
                              _move("降到 A 等待高度", ax, ay, hover)])]
    box_x, box_y = points["box"]["x"], points["box"]["y"]
    steps: list[tuple] = []
    if points["use_pump"]:
        steps.append(("pump_on", "開吸盤"))
    steps += [_move("下降到吸取高度", ax, ay, points["pick_z"])]
    if points["dwell_s"] > 0:
        steps.append(("dwell", "停留吸住", points["dwell_s"]))
    steps += [_move("升到安全高度", ax, ay, safe), _move("移到收集盒上方", box_x, box_y, safe),
              _move("降到放開高度", box_x, box_y, points["release_z"])]
    if points["use_pump"]:
        steps.append(("pump_off", "關吸盤放開"))
    steps += [_move("升到安全高度", box_x, box_y, safe), _move("回到等待點 A 上方", ax, ay, safe),
              _move("降回等待高度", ax, ay, hover)]
    return [("整圈", steps)]


# ------------------------------------------------------------------ runner
class StopRequested(Exception):
    pass


class TimingRunner:
    """Runs one measurement at a time in a background thread."""

    def __init__(self, store: TimingStore, *, clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep):
        self.store = store
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"status": "idle"}

    def status(self) -> dict[str, Any]:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def _set(self, **changes: Any) -> None:
        with self.lock:
            self.state.update(changes)

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def stop(self) -> bool:
        if not self.running():
            return False
        self.stop_event.set()
        return True

    def start(self, *, kind: str, points: Mapping[str, Any], repeats: int, speed: float,
              open_session: Callable[[], Any], command_text: Callable[[float, float, float, float], str],
              read_pose: Callable[[Any], Mapping[str, float]], background: bool = True) -> dict[str, Any]:
        if self.running():
            raise RuntimeError("已經有一個量測在執行，請等它結束或按停止。")
        if not 1 <= repeats <= MAX_REPEATS:
            raise ValueError(f"重複次數要在 1～{MAX_REPEATS} 之間。")
        run = {"run_id": uuid4().hex[:12], "kind": kind, "kind_label": KIND_LABELS[kind],
               "started_at": datetime.now(timezone.utc).isoformat(), "speed_mm_s": speed,
               "repeat_target": repeats, "points": dict(points), "repeats": [], "status": "running",
               "detail": ""}
        self.stop_event.clear()
        with self.lock:
            self.state = {"status": "running", "run": run, "step": "準備中", "repeat_index": 0}
        worker = lambda: self._work(run, open_session, command_text, read_pose)
        if background:
            self.thread = threading.Thread(target=worker, name="motion-timing", daemon=True)
            self.thread.start()
        else:
            worker()
        return self.status()

    def _work(self, run, open_session, command_text, read_pose) -> None:
        pump_used = False
        arm = None
        try:
            with open_session() as arm:
                current = read_pose(arm)
                self._execute(arm, setup_steps(run["points"], current), run, command_text)
                for index in range(run["repeat_target"]):
                    self._set(repeat_index=index + 1)
                    timed: dict[str, float] = {}
                    steps_log: list[dict[str, Any]] = []
                    for name, steps in repeat_segments(run["kind"], run["points"]):
                        pump_used = pump_used or any(step[0] == "pump_on" for step in steps)
                        start = self.clock()
                        steps_log += self._execute(arm, steps, run, command_text)
                        timed[name] = round(self.clock() - start, 3)
                    run["repeats"].append({"index": index + 1, "segments": timed, "steps": steps_log})
                    self._set(run=run)
                run["status"] = "done"
        except StopRequested:
            run["status"], run["detail"] = "stopped", "已按停止；手臂停在最後完成的動作位置。"
        except Exception as error:  # report every controller/SDK failure on the page
            run["status"], run["detail"] = "error", str(error) or error.__class__.__name__
        finally:
            if pump_used and arm is not None:
                try:
                    arm.pump_off()
                except Exception:
                    pass
            run["finished_at"] = datetime.now(timezone.utc).isoformat()
            self._save(run)
            self._set(status=run["status"], run=run, step="")

    def _execute(self, arm, steps, run, command_text) -> list[dict[str, Any]]:
        log = []
        for step in steps:
            if self.stop_event.is_set():
                raise StopRequested()
            kind, label = step[0], step[1]
            self._set(step=label)
            start = self.clock()
            if kind == "move":
                _, _, x, y, z = step
                arm.send_msg(command_text(x, y, z, run["speed_mm_s"]), wait_ok=True, wait_idle=True)
            elif kind == "pump_on":
                arm.pump_suction()
            elif kind == "pump_off":
                arm.pump_off()
            elif kind == "dwell":
                self.sleep(step[2])
            log.append({"label": label, "seconds": round(self.clock() - start, 3)})
        return log

    def _save(self, run: Mapping[str, Any]) -> None:
        def change(payload):
            payload["arm_runs"] = (payload["arm_runs"] + [dict(run)])[-MAX_ARM_RUNS:]
            payload["last_points"] = {"kind": run["kind"], **run["points"]}
        try:
            self.store.update(change)
        except Exception as error:
            with self.lock:
                self.state["save_error"] = str(error)


# ------------------------------------------------- 08_動態吸取/config.json
def dynamic_config_path(project_root: Path) -> Path:
    return Path(project_root).resolve().parent.parent / "08_動態吸取" / "config.json"


_CONFIG_FIELDS = {
    "belt_speed_mm_s": ("belt", "speed_mm_s"),
    "lead_time_s": ("timing", "lead_time_s"),
    "lateral_move_s": ("timing", "lateral_move_s"),
}


def read_dynamic_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"found": False, "path": str(path)}
    config = json.loads(path.read_text(encoding="utf-8"))
    right = (config.get("arms") or {}).get("right") or {}
    speeds = {f"{name}_speed_mm_s": (round(float(right[f"{name}_speed_mm_min"]) / 60, 1)
                                      if right.get(f"{name}_speed_mm_min") is not None else None)
              for name in ("travel", "descend")}
    return {"found": True, "path": str(path),
            "values": {**{field: config.get(section, {}).get(key) for field, (section, key) in _CONFIG_FIELDS.items()},
                       **speeds, "camera_exposure": (config.get("camera") or {}).get("exposure")},
            "right_arm_points": right_arm_points(config)}


def right_arm_points(config: Mapping[str, Any]) -> dict[str, Any] | None:
    return arm_points(config, "right")


def arm_points(config: Mapping[str, Any], arm_id: str) -> dict[str, Any] | None:
    """Use the inner lane for wait/pick height and the higher belt for safe/release."""
    try:
        inner, outer = {"right": ("L3", "L4"), "left": ("L2", "L1")}[arm_id]
        arm = config["arms"][arm_id]
        lanes, h = arm["lanes"], arm["heights_above_belt_mm"]
        belt = {name: float(lanes[name].get("belt_z", arm.get("belt_z"))) for name in (inner, outer)}
        box = (arm.get("ng_boxes") or {}).get("eraser") or {}
        top = max(belt.values())
        return {"lane_a": {"x": float(lanes[inner]["x"]), "y": float(lanes[inner]["y"])},
                "lane_b": {"x": float(lanes[outer]["x"]), "y": float(lanes[outer]["y"])},
                "box": {"x": box.get("x"), "y": box.get("y")},
                "hover_z": round(belt[inner] + float(h["hover"]), 2),
                "pick_z": round(belt[inner] + float(h["pick"]["eraser"]), 2),
                "safe_z": round(top + float(h["safe"]), 2),
                "release_z": round(top + float(h["release"]), 2),
                "lateral_mode": arm.get("lateral_move_at", "safe")}
    except (KeyError, TypeError, ValueError):
        return None


def apply_to_dynamic_config(path: Path, values: Mapping[str, float]) -> dict[str, Any]:
    """Replace only the given numbers; keep the rest of the file (comments, layout) as it is."""
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    text = path.read_text(encoding="utf-8")
    config = json.loads(text)
    changed = {}
    for field, value in values.items():
        if field not in _CONFIG_FIELDS:
            raise ValueError(f"不能寫入 {field}。")
        number = _number(value, field)
        if number <= 0:
            raise ValueError(f"{field} 必須大於 0。")
        section, key = _CONFIG_FIELDS[field]
        block = re.search(r'"%s"\s*:\s*\{' % re.escape(section), text)
        if block is None:
            raise ValueError(f"config.json 沒有 {section} 區塊。")
        end = text.index("}", block.end())
        pattern = re.compile(r'("%s"\s*:\s*)(-?[0-9.eE+]+|null)' % re.escape(key))
        match = pattern.search(text, block.end(), end)
        if match is None:
            raise ValueError(f"config.json 的 {section} 區塊沒有 {key}。")
        text = text[:match.start(2)] + f"{number:g}" + text[match.end(2):]
        changed[field] = {"old": config.get(section, {}).get(key), "new": number}
    json.loads(text)  # never write a broken file
    backup = path.with_name(f"config.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    return {"path": str(path), "backup": str(backup), "changed": changed}


def set_timing_number(path: Path, key: str, number: float) -> dict[str, Any]:
    """Write one number into the timing block, adding the key after lead_time_s if missing."""
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    original = path.read_text(encoding="utf-8")
    config = json.loads(original)
    block = re.search(r'"timing"\s*:\s*\{', original)
    if block is None:
        raise ValueError("config.json 沒有 timing 區塊。")
    end = original.index("}", block.end())
    value = f"{round(number, 2):g}"
    match = re.compile(r'("%s"\s*:\s*)(-?[0-9.eE+]+|null)' % re.escape(key)).search(original, block.end(), end)
    if match:
        text = original[:match.start(2)] + value + original[match.end(2):]
    else:
        anchor = re.compile(r'"lead_time_s"\s*:\s*-?[0-9.eE+]+\s*,').search(original, block.end(), end)
        if anchor is None:
            raise ValueError("config.json 的 timing 區塊沒有 lead_time_s。")
        line_start = original.rfind("\n", 0, anchor.start()) + 1
        indent = original[line_start:anchor.start()]
        text = original[:anchor.end()] + f'\n{indent}"{key}": {value},' + original[anchor.end():]
    if json.loads(text)["timing"].get(key) != round(number, 2):
        raise ValueError(f"寫入 {key} 後核對不符，未儲存。")
    backup = path.with_name(f"config.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    backup.write_text(original, encoding="utf-8")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    return {"path": str(path), "backup": str(backup),
            "changed": {key: {"old": config.get("timing", {}).get(key), "new": round(number, 2)}}}


ARM_SPEED_LIMITS_MM_S = (5.0, 50.0)


def set_arm_speeds(path: Path, travel_mm_s: float, descend_mm_s: float) -> dict[str, Any]:
    """改右手臂的搬運／下降速度（mm/s → config 的 mm/min）。

    提前量不自動改：2026-12-01 實測下降 26 mm，25 mm/s 約 1.07 秒、50 mm/s 仍約 1.12 秒
    （短距離大多是加減速和通訊時間），按比例換算反而會讓手臂晚到。改速度後請空跑確認落點。
    """
    lo, hi = ARM_SPEED_LIMITS_MM_S
    travel, descend = _number(travel_mm_s, "搬運速度"), _number(descend_mm_s, "下降速度")
    for label, value in (("搬運速度", travel), ("下降速度", descend)):
        if not lo <= value <= hi:
            raise ValueError(f"{label}要在 {lo:g}～{hi:g} mm/s 之間。")
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    text = path.read_text(encoding="utf-8")
    config = json.loads(text)
    right = config["arms"]["right"]
    old_travel, old_descend = right["travel_speed_mm_min"] / 60, right["descend_speed_mm_min"] / 60
    block = re.search(r'"right"\s*:\s*\{', text)
    for key, value in (("travel_speed_mm_min", travel * 60), ("descend_speed_mm_min", descend * 60)):
        pattern = re.compile(r'("%s"\s*:\s*)(-?[0-9.eE+]+)' % key)
        match = pattern.search(text, block.end())
        text = text[:match.start(2)] + f"{round(value):d}" + text[match.end(2):]
    checked = json.loads(text)  # never write a broken file
    assert checked["arms"]["right"]["travel_speed_mm_min"] == round(travel * 60)
    backup = path.with_name(f"config.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    lead = float(config["timing"]["lead_time_s"])
    return {"travel_mm_s": {"old": round(old_travel, 1), "new": travel},
            "descend_mm_s": {"old": round(old_descend, 1), "new": descend},
            "lead_time_s": {"old": lead, "new": lead}, "backup": str(backup)}


def set_camera_exposure(path: Path, exposure) -> dict[str, Any]:
    """俯視鏡頭曝光：None = 自動；數字 = 固定（DirectShow -13～0，越小越暗）。"""
    if exposure is not None:
        exposure = _number(exposure, "曝光")
        if not -13 <= exposure <= 0:
            raise ValueError("曝光要在 -13～0 之間（例如 -6、-7），或選自動。")
        exposure = round(exposure, 1)
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    text = path.read_text(encoding="utf-8")
    config = json.loads(text)
    block = re.search(r'"camera"\s*:\s*\{', text)
    match = re.compile(r'("exposure"\s*:\s*)(-?[0-9.eE+]+|null)').search(text, block.end()) if block else None
    if match is None:
        raise ValueError("config.json 的 camera 區塊沒有 exposure。")
    text = text[:match.start(2)] + ("null" if exposure is None else f"{exposure:g}") + text[match.end(2):]
    json.loads(text)
    backup = path.with_name(f"config.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    return {"exposure": {"old": (config.get("camera") or {}).get("exposure"), "new": exposure}, "backup": str(backup)}
