"""Run 08_動態吸取's vision and arm programs from the 5174 page.

The two programs stay ordinary Python scripts in 08_動態吸取; this module only
starts them, shows what they print, and asks them to stop through a stop file so
their own clean-up (pump off, save CSV) always runs.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .arm_registry import ARM_IDS
from .left_pick_setup import validate_enabled_left

MODES = {"check": "只開鏡頭", "dry": "空跑", "live": "實吸"}
_PICKED = re.compile(r"→ picked")
_MISSED = re.compile(r"→ missed\s*(\S*)")
_DONE = re.compile(r"\[完成\]\s+(\S+)\s+(OK|NG|未判定)")
_ITEM = re.compile(r"\[完成\]\s+(\S+)\s+(OK|NG|未判定)\s+道=(\S*)\s+ID=(\S+)\s+完整畫面=(\d+)/(\d+)\s+瑕疵畫面=(\d+)(?:\s+最高瑕疵信心=([\d.]+))?(?:\s+EID=(\S+))?")
_ARM_RESULT = re.compile(r"\[(\w+)\]\s+(\S+)\s+(\S+)\s+→\s+(picked|missed)(?:\s+([^\s=]+)(?=\s|$))?.*?\sID=(\S+)(?:\s+EID=(\S+))?")
_ALIGN_OFFSET = re.compile(r"對準偏移=([+-]?[\d.]+)mm")
_ARM_STATE = re.compile(r"\[(\w+)\]\s+狀態=(\S+)(?:\s+ID=(\S+))?")
# 流程圖四步：鏡頭判定 → 預測到達 → 對準下降 → 放入收集盒
_STATE_STEP = {"排定吸取": 2, "對準物品": 2, "等待到達": 2, "下降吸取": 3, "送往收集盒": 4, "放入收集盒": 4, "回等待點": 4}
_TIMING = re.compile(r"觸發晚=(-?[\d.]+)ms 下降=([\d.]+)s 一圈=([\d.]+)s(?: 換道=([\d.]+)s)?")


def find_python(folder: Path) -> str:
    """The Python that has ultralytics + wlkata_mirobot (the one used for 08 by hand)."""
    candidates = [os.environ.get("DYNAMIC_PICK_PYTHON", ""), shutil.which("python") or "",
                  str(Path.home() / "AppData/Local/Programs/Python/Python310/python.exe")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and "WindowsApps" not in candidate:
            return candidate
    raise RuntimeError("找不到執行 08 動態吸取用的 Python（需要裝有 ultralytics 與 wlkata_mirobot）。")


class ScriptProcess:
    """One child program with its printed lines kept in memory."""

    def __init__(self, name: str, folder: Path, python: Callable[[], str], max_lines: int = 500):
        self.name = name
        self.folder = Path(folder)
        self._python = python
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._lines: deque = deque(maxlen=max_lines)
        self._seq = 0
        self._args: list[str] = []
        self._label = ""
        self._started_at: float | None = None
        self._ended_at: float | None = None
        self.stop_file = self.folder / f".stop_{name}"

    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self, script: str, args: list[str], label: str, extra_env: dict[str, str] | None = None):
        with self._lock:
            if self.running():
                raise RuntimeError(f"{label}已經在執行。")
            self.stop_file.unlink(missing_ok=True)
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            env.pop("DEVICE_API_KEY", None)
            env.update(extra_env or {})
            command = [self._python(), "-u", script, *args, "--stop-file", str(self.stop_file)]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._process = subprocess.Popen(command, cwd=self.folder, env=env, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             encoding="utf-8", errors="replace", creationflags=flags)
            self._args, self._label = args, label
            self._started_at, self._ended_at = time.time(), None
            self._append(f"=== 開始：{label} ===")
            threading.Thread(target=self._read, args=(self._process,), daemon=True,
                             name=f"dynamic-{self.name}-log").start()

    def _append(self, text: str):
        self._seq += 1
        self._lines.append({"seq": self._seq, "t": time.time(), "text": text.rstrip()})

    def _read(self, process: subprocess.Popen):
        assert process.stdout is not None
        for line in process.stdout:
            if line.strip():
                with self._lock:
                    self._append(line)
        code = process.wait()
        with self._lock:
            self._ended_at = time.time()
            self._append(f"=== 已結束（代碼 {code}）===" if code else "=== 已結束 ===")

    def stop(self, wait_s: float) -> bool:
        """Ask nicely through the stop file; force only if it does not end in time."""
        process = self._process
        if process is None or process.poll() is not None:
            return False
        self.stop_file.touch()
        try:
            process.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            with self._lock:
                self._append("=== 沒有在時間內結束，強制關閉 ===")
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        self.stop_file.unlink(missing_ok=True)
        return True

    def current_rows(self) -> list[dict[str, Any]]:
        """這一次執行（最近一次啟動之後）印出的每一行。"""
        with self._lock:
            started = self._started_at
            return [row for row in self._lines if started and row["t"] >= started]

    def status(self, since: int = 0) -> dict[str, Any]:
        with self._lock:
            lines = list(self._lines)
            process = self._process
        exit_code = None if process is None else process.poll()
        return {"running": self.running(), "label": self._label, "args": self._args,
                "exit_code": exit_code, "started_at": self._started_at, "ended_at": self._ended_at,
                "lines": [row for row in lines if row["seq"] > since],
                "last_seq": lines[-1]["seq"] if lines else 0,
                "counts": count_lines(row["text"] for row in lines if self._started_at
                                      and row["t"] >= self._started_at)}


def _summary(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {"median": round(median, 3), "min": round(ordered[0], 3), "max": round(ordered[-1], 3),
            "count": len(ordered)}


def count_lines(lines) -> dict[str, Any]:
    counts = {"picked": 0, "missed": 0, "missed_reasons": {}, "ok": 0, "ng": 0, "undecided": 0, "relinked": 0,
              "items": []}
    late, descend, cycle, lane_change = [], [], [], []
    for text in lines:
        if _PICKED.search(text):
            counts["picked"] += 1
        missed = _MISSED.search(text)
        if missed:
            counts["missed"] += 1
            reason = missed.group(1) if missed.group(1) and not missed.group(1).startswith("ID=") else "unknown"
            counts["missed_reasons"][reason] = counts["missed_reasons"].get(reason, 0) + 1
        done = _DONE.search(text)
        if done:
            counts[{"OK": "ok", "NG": "ng"}.get(done.group(2), "undecided")] += 1
        item = _ITEM.search(text)
        if item:
            counts["items"].append({"product": item.group(1), "status": item.group(2), "lane": item.group(3),
                                    "track_id": item.group(4), "complete": int(item.group(5)),
                                    "frames": int(item.group(6)), "defect": int(item.group(7)),
                                    "defect_conf": float(item.group(8)) if item.group(8) else None})
        if text.startswith("[接回]"):
            counts["relinked"] += 1
        timing = _TIMING.search(text)
        if timing:
            late.append(float(timing.group(1)))
            descend.append(float(timing.group(2)))
            cycle.append(float(timing.group(3)))
            if timing.group(4) and float(timing.group(4)) > 0:
                lane_change.append(float(timing.group(4)))
    counts["timing"] = {"fire_late_ms": _summary(late), "descend_s": _summary(descend),
                        "cycle_s": _summary(cycle), "lane_change_s": _summary(lane_change)}
    return counts


def presentation(vision_rows, arm_rows, mode=None) -> dict[str, Any]:
    """13 展示頁用：每件物品（鏡頭判定 + 手臂結果）、四道最新狀態、目前流程步驟、收集盒件數。"""
    events, by_id = [], {}
    for row in vision_rows:
        item = _ITEM.search(row["text"])
        if item:
            event = {"t": row["t"], "id": item.group(4), "event_id": item.group(9),
                     "product": item.group(1), "status": item.group(2),
                     "lane": item.group(3), "arm": None, "reason": ""}
            events.append(event)
            if event["status"] == "NG":
                key = event["event_id"] or (event["product"], event["lane"], event["id"])
                by_id[key] = event
    arm_state, arm_state_t, arm_state_id = None, None, None
    boxes, boxes_by_arm, arms = {}, {}, {}
    for row in arm_rows:
        result = _ARM_RESULT.search(row["text"])
        if result:
            arm_id, lane, product, outcome, reason, short, event_id = result.groups()
            key = event_id or (product, lane, short)
            event = by_id.get(key)
            if event is None:             # 手臂先記到（例如程式重開）：還是列出來
                event = {"t": row["t"], "id": short, "event_id": event_id, "product": product, "status": "NG", "lane": lane,
                         "arm": None, "reason": ""}
                events.append(event)
                by_id[key] = event
            event["arm"] = outcome
            if arm_id in ARM_IDS:
                event["arm_id"] = arm_id
                summary = arms.setdefault(arm_id, {"picked": 0, "missed": 0})
                summary[outcome] += 1
            offset = _ALIGN_OFFSET.search(row["text"])
            if offset:
                event.update(arm_id=arm_id, align_offset_mm=float(offset.group(1)),
                             align_limited="已到手臂可及或滑道邊界" in row["text"])
            event["reason"] = "" if outcome == "picked" else (reason or "")
            if outcome == "picked" and mode == "live":
                boxes[product] = boxes.get(product, 0) + 1
                if arm_id in ARM_IDS:
                    arm_boxes = boxes_by_arm.setdefault(arm_id, {})
                    arm_boxes[product] = arm_boxes.get(product, 0) + 1
            continue
        state = _ARM_STATE.search(row["text"])
        if state:
            arm_id, arm_state, arm_state_id = state.groups()
            arm_state_t = row["t"]
            if arm_id in ARM_IDS:
                summary = arms.setdefault(arm_id, {"picked": 0, "missed": 0})
                summary.update(state=arm_state, state_at=arm_state_t, item_id=arm_state_id)
    events.sort(key=lambda event: event["t"])
    lanes = {}
    for event in events:
        if event["lane"]:
            lanes[event["lane"]] = event
    step = _STATE_STEP.get(arm_state, 1 if events or vision_rows else 0)
    return {"events": events[-10:][::-1], "lanes": lanes, "boxes": boxes,
            "boxes_by_arm": boxes_by_arm, "arms_by_id": arms,
            "arm_state": arm_state, "arm_state_t": arm_state_t, "arm_state_id": arm_state_id, "step": step}


def cloud_log_status(vision_rows, arm_rows) -> dict[str, Any]:
    """Report startup and failure evidence without exposing log content or claiming receipt."""
    enabled = None
    last_problem = None
    for row in vision_rows:
        line = row["text"]
        if line.startswith("鏡頭已開啟（"):
            if line.endswith("會上傳 Render。"):
                enabled = True
            elif line.endswith("不上傳 Render。"):
                enabled = False
        if line.startswith(("[Render 拒絕]", "[Render 網路異常]")):
            last_problem = row["t"]
    for row in arm_rows:
        if row["text"].startswith("[網頁回傳失敗]"):
            last_problem = max(last_problem or 0, row["t"])
    return {"vision_upload_enabled": enabled, "last_problem_at": last_problem}


class LeftTransferCheck:
    """Session-only evidence for the horizontal box and return segments."""
    def __init__(self, side='left'):
        self.side = side
        self.follow = False
        self.source = None
        self.approved = False

    def choose(self, follow):
        if self.follow != follow:
            self.follow = follow
            self.source = None
            self.approved = False

    def validate(self, runner, mode, selected):
        if not self.follow or self.side not in selected or mode == "check":
            return
        raw = (runner.folder / "config.json").read_bytes()
        cfg = json.loads(raw)
        arm = cfg["arms"][self.side]
        direction = arm.get("world_x_slope") or []
        name = "左臂" if self.side == "left" else "右臂"
        if not (arm.get("follow_belt") is True and len(direction)==2
                and all(math.isfinite(v) for v in direction) and math.hypot(*direction)>0
                and cfg["belt"]["speed_mm_s"]>0 and cfg["timing"]["vacuum_dwell_s"]>0):
            raise ValueError(name+"跟帶需要開啟跟帶設定、有效方向、正帶速及停留時間。")
        if mode=="live" and (not self.approved or raw!=self.source):
            raise ValueError(name+"跟帶尚未核對。請完成送盒空跑並確認，或切回原地吸取。")

    def status(self, runner):
        valid = self.source is not None and self.source == (runner.folder / "config.json").read_bytes()
        lanes = ("L1", "L2") if self.side == "left" else ("L3", "L4")
        required = {f"{lane} {product}" for lane in lanes for product in ("eraser", "correction-tape")}
        completed = set()
        followed = set()
        if valid and runner.mode == "dry" and not runner.busy() and runner.arm.status()["exit_code"] == 0:
            for row in runner.arm.current_rows():
                text = row["text"]
                if "發生錯誤" in text:
                    completed.clear()
                    break
                for pair in required:
                    if text == f"[{self.side}] FOLLOW_OK {pair}":
                        followed.add(pair)
                    if text.startswith(f"[{self.side}] {pair} → picked ") and (not self.follow or pair in followed):
                        completed.add(pair)
        return {"missing": sorted(required - completed), "approved": valid and self.approved, "follow": self.follow}

    def prepare(self, runner, mode, selected, skip_box, config):
        if mode == "dry":
            self.approved = False
            self.source = None
        if self.side not in selected or mode == "check":
            return None
        self.validate(runner, mode, selected)
        raw = (runner.folder / "config.json").read_bytes()
        settings = json.loads(raw)
        arm = settings["arms"][self.side]
        if mode == "dry":
            self.approved = False
            self.source = raw if not skip_box and (self.follow or arm.get("continuous_path")) else None
            if self.source is None and "follow_belt" not in arm:
                return None
        elif not self.approved or raw != self.source:
            if self.follow:
                raise RuntimeError("跟帶核對失效，請重新空跑")
            if not arm.get("stage1_dry_verified") or not arm.get("follow_belt"):
                return None
        if config is not None and config["arms"] != settings["arms"]:
            raise RuntimeError("手臂設定變更，請重新空跑")
        arm["follow_belt"] = self.follow
        if mode == "live":
            arm["stage1_dry_verified"] = True
        return settings


class DynamicPickRunner:
    def __init__(self, folder: Path, python: Callable[[], str] | None = None):
        self.folder = Path(folder)
        resolve = python or (lambda: find_python(self.folder))
        self.vision = ScriptProcess("vision", self.folder, resolve)
        self.arm = ScriptProcess("arm", self.folder, resolve)
        self.mode: str | None = None
        self.transfer = LeftTransferCheck()
        self.right_transfer = LeftTransferCheck("right")
        self._run_plan: tuple[tuple[str, ...], dict[str, str]] | None = None
        self._preview_directory = None
        self.preview_camera: tuple[int, str] | None = None
        self.embedded_preview = False
        self.presentation_lead_s: float | None = None
        self.view_since = 0.0          # 13 展示頁「清空畫面」的時間；之前的不顯示

    def busy(self) -> bool:
        return self.vision.running() or self.arm.running()

    def _check_folder(self):
        for script in ("vision_trigger.py", "arm_picker.py", "config.json"):
            if not (self.folder / script).exists():
                raise FileNotFoundError(f"找不到 {self.folder / script}")

    def prepare_run(self, mode: str) -> tuple[tuple[str, ...], dict[str, str]]:
        """Read the selected arms and their lane assignments before hardware handoff."""
        if mode not in MODES:
            raise ValueError("模式必須是 check（只開鏡頭）、dry（空跑）或 live（實吸）。")
        if mode == "check":
            return (), {}
        config = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))
        arms = config.get("arms") or {}
        # A legacy right-arm configuration may omit the enable flag.
        selected = tuple(arm_id for arm_id in ARM_IDS
                         if arm_id in arms and arms[arm_id].get("enabled", arm_id == "right") is True)
        if not selected:
            raise ValueError("沒有啟用的手臂。請到「分工與收集盒」確認參與動態吸取的手臂。")
        if "left" in selected:
            validate_enabled_left(config, arms["left"])
        # The 08 CLI's "both" includes every arm in the file.
        if len(selected) == 2 and set(arms) != set(selected):
            raise ValueError("雙臂運轉只支援右手臂與左手臂，請核對動態吸取的手臂設定。")
        lane_arms = {lane["id"]: lane["arm"] for lane in config.get("lanes", [])
                     if lane.get("arm") in selected}
        return selected, lane_arms

    def start(self, mode: str, *, upload: bool, api_key: str = "", skip_box: bool = True,
              plan: tuple[tuple[str, ...], dict[str, str]] | None = None,
              preview_camera: tuple[int, str] | None = None,
              presentation_config: dict[str, Any] | None = None, right_transfer_check: bool = False) -> None:
        if mode not in MODES:
            raise ValueError("模式必須是 check（只開鏡頭）、dry（空跑）或 live（實吸）。")
        if self.busy():
            raise RuntimeError("動態吸取已在執行，請先按停止。")
        self._check_folder()
        plan = self.prepare_run(mode) if plan is None else plan
        selected, _ = plan
        for check in (self.transfer, self.right_transfer):
            check.validate(self, mode, selected)
        key = api_key.strip()
        upload = bool(upload) and mode == "live"
        if upload and not key:
            raise ValueError("要上傳 Render 請先在網頁輸入金鑰；只測試請取消勾選上傳。")
        env = {"DEVICE_API_KEY": key} if upload else {}
        vision_args = [] if upload else ["--no-upload"]
        self._clear_preview()
        vision_script = "vision_trigger.py"
        vision_env = env
        config_args = []
        embedded = preview_camera is not None and presentation_config is None
        try:
            vision_config = presentation_config
            if getattr(self.arm, "fixed_belt_prediction", False) and mode in ("dry", "live"):
                if vision_config is None:
                    vision_config = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))
                vision_config = {**vision_config, "timing": {**vision_config.get("timing", {}), "use_item_speed": False}}
            if embedded or vision_config is not None:
                self._preview_directory = tempfile.TemporaryDirectory(prefix="v3-presentation-", ignore_cleanup_errors=True)
                directory = Path(self._preview_directory.name)
                if embedded:
                    vision_script = str(Path(__file__).with_name("presentation_preview.py").resolve())
                    vision_env = {**env, "V3_PRESENTATION_FRAME": str(directory / "frame.jpg")}
                if vision_config is not None:
                    config_path = directory / "config.json"
                    config_path.write_text(json.dumps(vision_config, ensure_ascii=False), encoding="utf-8")
                    config_args = ["--config", str(config_path)]
            self.vision.start(vision_script, vision_args + config_args, f"鏡頭辨識（{MODES[mode]}）", vision_env)
        except Exception:
            self._clear_preview()
            raise
        self.preview_camera = preview_camera
        self.embedded_preview = embedded
        self.presentation_lead_s = presentation_config["timing"]["lead_time_s"] if presentation_config is not None else None
        self.mode = mode
        self._run_plan = None
        if presentation_config is None:
            config_args = []
        if mode == "check":
            self._run_plan = plan
            return
        selection = "both" if len(selected) == 2 else selected[0]
        arm_args = ["--mode", mode, "--arm", selection, "--yes", "--home"]
        if skip_box and mode == "dry":
            arm_args.append("--skip-box")
        if not upload:
            arm_args.append("--no-upload")
        try:
            label = {"both": "雙手臂", "left": "左手臂", "right": "右手臂"}[selection]
            if getattr(self, "pair_run", None):
                left_config = self.transfer.prepare(self, mode, selected, skip_box, None)
                if left_config:
                    self.pair_run.config["arms"]["left"] = left_config["arms"]["left"]
                transfer_config = right_config = None
                self.right_transfer.approved=False
                self.right_transfer.source=None
            else:
                transfer_config = self.transfer.prepare(self, mode, selected, skip_box, presentation_config)
                right_config = self.right_transfer.prepare(self, mode, selected, skip_box or (mode == "dry" and not right_transfer_check and not self.right_transfer.follow), presentation_config)
            if right_config:
                if transfer_config:
                    transfer_config["arms"]["right"] = right_config["arms"]["right"]
                else:
                    transfer_config = right_config
            if transfer_config:
                if presentation_config:
                    transfer_config["timing"] = presentation_config["timing"]
                if self._preview_directory is None:
                    self._preview_directory = tempfile.TemporaryDirectory(prefix="v3-transfer-")
                arm_file = Path(self._preview_directory.name) / "arm.json"
                arm_file.write_text(json.dumps(transfer_config, ensure_ascii=False), encoding="utf-8")
                config_args = ["--config", str(arm_file)]
            self.arm.start("arm_picker.py", arm_args + config_args, f"{label}（{MODES[mode]}）", env)
        except Exception:
            self.right_transfer.source = None
            self.right_transfer.approved = False
            self.transfer.source = None
            self.transfer.approved = False
            self.vision.stop(wait_s=10)
            self._clear_preview()
            raise
        self._run_plan = plan

    def stop(self) -> dict[str, bool]:
        # Arm first: it may be mid-cycle (needs time to put the item in the box and turn the pump off).
        arm = self.arm.stop(wait_s=45)
        vision = self.vision.stop(wait_s=15)
        self._clear_preview()
        return {"arm": arm, "vision": vision}

    def _clear_preview(self):
        directory, self._preview_directory = self._preview_directory, None
        self.preview_camera = None
        self.embedded_preview = False
        self.presentation_lead_s = None
        if directory is not None:
            directory.cleanup()

    def preview_jpeg(self):
        directory = self._preview_directory
        if directory is None or not self.vision.running():
            return None
        try:
            with (Path(directory.name) / "frame.jpg").open("rb") as image:
                if time.time() - os.fstat(image.fileno()).st_mtime > 2:
                    return None
                jpeg = image.read(2 * 1024 * 1024 + 1)
                if len(jpeg) <= 2 * 1024 * 1024 and jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"):
                    return jpeg
        except OSError:
            return None
        return None

    def clear_view(self) -> float:
        self.view_since = time.time()
        return self.view_since

    def show(self) -> dict[str, Any]:
        since = self.view_since
        vision_current = self.vision.current_rows()
        arm_current = [] if self.mode == "check" else self.arm.current_rows()
        vision = [row for row in vision_current if row["t"] >= since]
        arm = [row for row in arm_current if row["t"] >= since]
        plan = self._run_plan
        started = self.vision.status()["started_at"]
        return {**presentation(vision, arm, self.mode),
                "vision_counts": count_lines(row["text"] for row in vision),
                "arm_counts": count_lines(row["text"] for row in arm),
                "cloud": cloud_log_status(vision_current, arm_current),
                "shown_since": max(since, started or 0) or None,
                "run_lane_arms": plan[1] if plan is not None else None}

    def status(self, since_vision: int = 0, since_arm: int = 0) -> dict[str, Any]:
        plan = self._run_plan
        return {"mode": self.mode, "busy": self.busy(), "folder": str(self.folder),
                "run_arms": list(plan[0]) if plan is not None else None,
                "vision": self.vision.status(since_vision), "arm": self.arm.status(since_arm)}
