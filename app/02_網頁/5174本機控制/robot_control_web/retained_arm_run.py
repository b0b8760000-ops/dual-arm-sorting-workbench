"""Run the unchanged pickup program using the website's existing serial handles.

The arm thread owns both controller locks until every worker has ended. Camera
inference remains a separate process. There is no global argv, cwd, environment,
SDK, or stdout replacement.
"""

from contextlib import contextmanager
import argparse
import hashlib
import importlib.util
import math
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

from .dynamic_pick_runner import ScriptProcess
from .motion import all_controller_command_guard, MotionLockedError


def transfer_feed(requested, label, previous, points):
    """Only the level box and return legs may exceed 50 mm/s."""
    level = (label in ("travel-box", "travel-home") and previous is not None
             and points and all(point[2] == previous[2] for point in points))
    return min(requested, 4800 if level else 3000)


def load_program(folder):
    core_name = "robot_control_web._retained_dynamic_core_" + hashlib.sha256(
        str(Path(folder).resolve()).encode("utf-8")).hexdigest()[:12]
    if core_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(core_name, Path(folder) / "dynamic_core.py")
        core = importlib.util.module_from_spec(spec)
        sys.modules[core_name] = core
        try:
            spec.loader.exec_module(core)
        except BaseException:
            sys.modules.pop(core_name, None)
            raise
    path = Path(folder) / "arm_picker.py"
    source = path.read_text(encoding="utf-8")
    old = "from dynamic_core import ("
    if source.count(old) != 1 or source.count("import requests") != 1:
        raise RuntimeError("吸取程式介面已改變，暫停啟動並核對連線交接。")
    namespace = {"__name__": "retained_arm_picker", "__file__": str(path)}
    # V3 forbids upload. Keep the backend independent of the vision Python's
    # optional requests package; --no-upload is enforced again by start().
    source = source.replace(old, f"from {core_name} import (").replace("import requests", "requests = None")
    exec(compile(source, str(path), "exec"), namespace)
    install_fixed_belt_prediction(namespace)
    install_left_lead_offset(namespace)
    return namespace


LEFT_LEAD_OFFSET_RANGE = (-1.0, 2.0)
LEAD_TOTAL_RANGE = (0.1, 5.0)


def left_lead_offset(cfg):
    """Extra lead (s) for the left arm only. Missing means 0; the right arm never reads it."""
    raw = (cfg.get("timing") or {}).get("left_lead_offset_s", 0)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise ValueError("左臂額外提前量必須是數字。")
    low, high = LEFT_LEAD_OFFSET_RANGE
    if not low <= raw <= high:
        raise ValueError(f"左臂額外提前量要在 {low:g}～+{high:g} 秒之間。")
    return round(float(raw), 2)


def left_lead_total(shared, offset):
    total = round(float(shared) + offset, 2)
    low, high = LEAD_TOTAL_RANGE
    if not low <= total <= high:
        raise ValueError(f"左臂提前量（共用 + 額外）= {total:g} 秒，需在 {low:g}～{high:g} 秒之間。")
    return total


def install_left_lead_offset(program):
    class LeftLeadWorker(program["ArmWorker"]):
        def __init__(self, name, acfg, pts, cfg, *args, **kwargs):
            super().__init__(name, acfg, pts, cfg, *args, **kwargs)
            if name != "left":
                return
            offset = left_lead_offset(cfg)
            if not offset:
                return
            self.lead_s = left_lead_total(self.lead_s, offset)
            self.scheduler.lead_s = self.lead_s
            program.get("print", print)(f"[left] 提前量 {self.lead_s:.2f} 秒（共用 + 左臂額外 {offset:+.2f}）")

    program["ArmWorker"] = LeftLeadWorker


def install_fixed_belt_prediction(program):
    class FixedBeltTable(program["ItemTable"]):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.use_item_speed = False
            self.speed_notes = {}

        def _gone(self, msg):
            item = self.items.get(msg["event_id"])
            if not item or item.state != "pending":
                return
            super()._gone(msg)
            lane = item.lane
            arm = self.lane_arm.get(lane)
            if arm not in self.active_arms:
                return
            if item.status != "NG":
                self.speed_notes[lane] = "未判定，未派工" if item.status == "UNDECIDED" else "非 NG"
                return
            if item.state != "pending":
                return
            if not all(math.isfinite(value) for value in (item.x_mm, item.y_mm, item.t_seen, item.t_arrive)):
                item.state, item.reason = "missed", "invalid_tracking"
                self.speed_notes[lane] = "追蹤座標或時間無效，跳過"
                if self.on_missed:
                    self.on_missed(item, arm)
                return

            note = f"採用固定 {self.belt_speed:.2f} mm/s"
            full = item.full_speed
            if full is not None and math.isfinite(full):
                note += f"，全程測速 {full:.2f} mm/s（僅記錄）"
            recent = item.measured_speed
            if recent is not None and math.isfinite(recent):
                note += f"，短段測速 {recent:.2f} mm/s（僅記錄）"
            self.speed_notes[lane] = note
            program.get("print", print)(f"[{arm}] {lane} {note}")

    def configured_speed_allows_pick(measured, belt_speed, tolerance):
        # This namespace belongs to one retained run. Camera speed stays in the
        # CSV while prediction and dispatch use the configured conveyor speed.
        return math.isfinite(belt_speed) and belt_speed > 0

    program.update(ItemTable=FixedBeltTable, speed_ok=configured_speed_allows_pick)


class _ThreadProcess:
    def __init__(self, target):
        self.code = None
        self.thread = threading.Thread(target=target, daemon=True, name="retained-arm-run")

    def poll(self):
        return self.code


class RetainedArmProcess(ScriptProcess):
    fixed_belt_prediction = True

    def __init__(self, folder, controllers, handle_for):
        super().__init__("arm", folder, lambda: "")
        self.controllers = controllers
        self.handle_for = handle_for
        self.sessions = {}
        self.program = None
        self.recovery = {"state": "not_started", "detail": "尚未啟動試吸"}

    def prepare(self, ports):
        if self.running():
            raise RuntimeError("試吸仍在執行。")
        self.program = load_program(self.folder)  # Check compatibility before any initialization.
        self.recovery = {"state": "preparing", "detail": "正在核對手臂連線"}
        if len(set(ports.values())) != len(ports):
            raise ValueError("兩臂不能使用同一 COM。")
        for name, port in ports.items():
            controller = self.controllers[name]
            try:
                if not controller.verify_ready(port):
                    controller.initialize(port, confirmed=True, workspace_clear=True)
                if not controller.verify_ready(port):
                    raise RuntimeError(f"{name} 初始化未完成。")
            except BaseException as error:
                raise RuntimeError(f"{name} 連線核對失敗，請檢查手臂後重新初始化：{error}") from error
        self.sessions = {}
        try:
            for name, port in ports.items():
                controller = self.controllers[name]
                self.sessions[name] = (controller.begin_dynamic_session(), self.handle_for(name), port)
        except BaseException:
            self.cancel_prepared()
            raise

    def cancel_prepared(self):
        if self.running():
            return
        if self.sessions:
            self._restore(True)
        else:
            self.recovery = {"state": "initialization_required", "detail": "啟動未完成，請核對連線與初始化狀態"}

    def _restore(self, successful):
        errors = []
        for name, (token, arm, _) in self.sessions.items():
            try:
                self.controllers[name].finish_dynamic_session(
                    token, successful and self.handle_for(name) is arm)
            except BaseException as error:
                errors.append(f"{name}：{error}")
        self.sessions = {}
        self.recovery = {"state": "initialization_required" if errors else "ready",
                         "detail": "；".join(errors) if errors else "已保留連線，可直接手動控制，無需再回 H"}
        return not errors

    def start(self, script, args, label, extra_env=None):
        if script != "arm_picker.py" or not self.sessions or self.program is None:
            raise RuntimeError("尚未準備手臂連線交接。")
        if "--no-upload" not in args:
            raise RuntimeError("保留連線模式需要停用上傳。")
        # Initialization is performed in prepare(), before the handle is lent.
        args = [value for value in args if value != "--home"]
        if extra_env and extra_env.get("DEVICE_API_KEY"):
            raise RuntimeError("保留連線模式僅供不上傳的本機運轉。")
        with self._lock:
            if self.running():
                raise RuntimeError("試吸仍在執行。")
            self.stop_file.unlink(missing_ok=True)
            self._args, self._label = list(args), label
            self._started_at, self._ended_at = time.time(), None
            self._append(f"=== 開始：{label}（保留連線）===")
            self.recovery = {"state": "running", "detail": "試吸使用中，停止後核對並恢復手動"}
            process = self._process = _ThreadProcess(lambda: self._run(list(args)))
            process.thread.start()

    @contextmanager
    def _controller_locks(self):
        # The start request still owns the locks briefly after starting this thread.
        deadline = time.monotonic() + 5
        while True:
            guard = all_controller_command_guard()
            try:
                guard.__enter__()
                break
            except MotionLockedError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
        try:
            yield
        finally:
            guard.__exit__(None, None, None)

    def _run(self, args):
        process = self._process
        program = self.program
        workers, receiver_threads, close_errors = [], [], []
        parent = self

        def log(*values, sep=" ", end="\n", **_):
            with parent._lock:
                parent._append(sep.join(map(str, values)))

        class Parser(argparse.ArgumentParser):
            def parse_args(self, *_, **__):
                return super().parse_args(args + ["--stop-file", str(parent.stop_file)])

        class Driver(program["RealArm"]):
            def __init__(self, name, port):
                _, arm, expected_port = parent.sessions[name]
                if port != expected_port or parent.handle_for(name) is not arm:
                    raise RuntimeError("手臂連線在交接期間變更。")
                self.name, self.arm, self._last_target = name, arm, None
                log(f"[{self.name}] 沿用已初始化連線，不重複回 H")

            def move(self, x, y, z, speed, label=""):
                feed = transfer_feed(speed, label, self._last_target, [(x, y, z)])
                return super().move(x, y, z, feed, label)

            def move_path(self, points, speed, label=""):
                feed = transfer_feed(speed, label, self._last_target, points)
                return super().move_path(points, feed, label)

            def home(self, timeout_s=90):
                raise RuntimeError("回 H 必須在網站交接連線前完成。")

            def close(self):
                try:
                    self.arm.pump_off()
                except BaseException as error:
                    close_errors.append(error)

        class Worker(program["ArmWorker"]):
            def __init__(self, *values, **options):
                super().__init__(*values, **options)
                self.transfer_speed = self.acfg["travel_speed_mm_min"]
                # The base scheduler also uses this speed to estimate alignment time.
                self.acfg = dict(self.acfg, travel_speed_mm_min=min(3000, self.transfer_speed))
                workers.append(self)

            def _path(self, points, label):
                queue_return = getattr(self,"queue_l4_return",None)
                if queue_return and queue_return(points,label):
                    return
                if self.stage1_motion and self.acfg.get("continuous_path", False):
                    return self.driver.move_path(points, self.transfer_speed, label)
                for x, y, z in points:
                    self._move(x, y, z, label, self.transfer_speed)

            def _move(self, x, y, z, label, speed=None):
                super()._move(x, y, z, label, speed)
                if label == "follow-belt":
                    self.follow_completed = True

            def pick_cycle(self, lane, product, at=None, item=None):
                self.follow_completed = False
                result = super().pick_cycle(lane, product, at=at, item=item)
                if self.acfg.get("follow_belt") and self.stage1_motion:
                    if self.follow_completed:
                        log(f"[{self.name_}] FOLLOW_OK {lane} {product}")
                    else:
                        log(f"[{self.name_}] {lane} {product} 跟帶距離不足，該件原地吸取")
                return result

            def run(self):
                try:
                    super().run()
                except BaseException as error:
                    self.error = error
                    self.stop_event.set()
                    log(f"[{self.name_}] 試吸執行緒異常：{error}")

        class ReceiverThread(threading.Thread):
            def __init__(self, *values, **options):
                super().__init__(*values, **options)
                receiver_threads.append(self)

            def run(self):
                try:
                    super().run()
                except BaseException as error:
                    close_errors.append(error)
                    for worker in workers:
                        worker.stop_event.set()
                    log(f"收訊執行緒異常：{error}")

        class ThreadModule:
            Thread = ReceiverThread

            def __getattr__(self, name):
                return getattr(threading, name)

        program.update(RealArm=Driver, ArmWorker=Worker, print=log,
                       argparse=SimpleNamespace(ArgumentParser=Parser), threading=ThreadModule())
        code = 1
        try:
            with self._controller_locks():
                try:
                    program["main"]()
                    if close_errors or any(getattr(w, "error", None) for w in workers):
                        raise RuntimeError("試吸或吸盤收尾失敗，需要重新初始化。")
                    code = 0
                except BaseException as error:
                    log(f"試吸結束異常：{error}")
                finally:
                    # A core join timeout must never expose a still-moving arm as Idle.
                    for worker in workers + receiver_threads:
                        if worker.ident is not None:
                            if worker.is_alive():
                                log("正在等候試吸執行緒完成收尾，仍禁止手動操作。")
                            worker.join()
                    if close_errors or any(getattr(w, "error", None) for w in workers):
                        code = 1
                    # Recheck pump-off after any worker that outlived the core's
                    # bounded join has actually ended.
                    for _, arm, _ in self.sessions.values():
                        try:
                            arm.pump_off()
                        except BaseException as error:
                            log(f"吸盤收尾失敗：{error}")
                            code = 1
                    if not self._restore(code == 0):
                        code = 1
                    log(self.recovery["detail"])
        except BaseException as error:
            log(f"連線交接失敗：{error}")
            self._restore(False)
            code = 1
        finally:
            with self._lock:
                self._ended_at = time.time()
                self._append(f"=== 已結束（代碼 {code}）===" if code else "=== 已結束 ===")
                process.code = code

    def stop(self, wait_s):
        process = self._process
        if process is None or not self.running():
            return False
        self.stop_file.touch()
        process.thread.join(timeout=wait_s)
        if self.running():
            raise RuntimeError("手臂仍在收尾，保留連線並禁止手動操作。請查看狀態，勿重複啟動。")
        self.stop_file.unlink(missing_ok=True)
        return True

    def status(self, since=0):
        return {**super().status(since), "manual_recovery": dict(self.recovery)}
