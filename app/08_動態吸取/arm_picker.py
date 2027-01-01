"""手臂動態吸取：接收 vision_trigger.py 的資料，在算好的時間下降吸取 NG 品。

三種模式（一定要照順序用）：
    python arm_picker.py --mode sim              # 模擬：不連手臂，只看排隊和時間是否合理
    python arm_picker.py --mode dry  --arm right # 空跑：手臂會動、會下降，但不開吸盤（校正提前量）
    python arm_picker.py --mode live --arm right # 實吸：開吸盤，吸起 NG 放入收集盒

安全設計：
- 由 config.json 的已校正點位算出對準、跟帶、繞行路徑
- dry / live 啟動前顯示所有點位，只問一次 yes；之後自動連續執行
- 按 Ctrl+C 結束：會關吸盤、斷線。軟體停止不能取代實體急停
"""

import argparse
import csv
import json
import math
import os
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from dynamic_core import (BASE_DIR, travel_waypoints, aligned_pick_xy, arrival_speed, belt_follow_points, ArmScheduler, Item, lanes_from_config, load_config,
                          predict_arrival, resolve_arm_points, speed_ok)

RESULT_CSV = BASE_DIR / "arm_result.csv"
RESULT_COLUMNS = ["time", "mode", "arm", "event_id", "lane", "product", "result", "reason",
                  "measured_speed_mm_s", "predicted_arrival", "fire_planned", "fire_actual",
                  "fire_late_ms", "descend_done_s", "cycle_s", "lane_change_s",
                  "align_offset_mm", "align_limited", "speed_used", "speed_source",
                  "full_speed_mm_s", "belt_only_arrival", "x_seen_mm", "t_seen"]


def short_id(event_id):
    """事件編號最後一段 = 鏡頭的追蹤編號（13 展示頁用來把鏡頭判定和手臂結果對起來）。"""
    return str(event_id).rsplit("-", 1)[-1]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sleep_until(t_target):
    """精準等待：先粗睡，最後 20 ms 用忙等，避免 Windows 睡眠誤差。"""
    while True:
        remaining = t_target - time.time()
        if remaining <= 0:
            return
        if remaining > 0.03:
            time.sleep(min(remaining - 0.02, 0.05))


# ============================ 手臂驅動 ============================

class SimArm:
    """模擬手臂：不送任何指令，只用固定秒數假裝動作。"""

    def __init__(self, name, timing):
        self.name = name
        self.lateral_s = float(timing["lateral_move_s"])

    def move(self, x, y, z, speed, label=""):
        short = label.startswith(("down", "up", "follow", "lift", "back", "align"))
        time.sleep(0.6 if short else self.lateral_s)

    def move_path(self, points, speed, label=""):
        time.sleep(self.lateral_s + 0.6)   # 連續路線：當成一次搬運

    def pump_on(self):
        pass

    def pump_off(self):
        time.sleep(1.0)  # 真的 SDK pump_off 會等 1 秒放氣

    def close(self):
        pass


class RealArm:
    """WLKATA Mirobot（與 5174 / right_arm_world_approach_test.py 相同的指令格式）。"""

    def __init__(self, name, port):
        from wlkata_mirobot import WlkataMirobot
        self.name = name
        self.arm = WlkataMirobot(portname=port, debug=False)
        self._last_target = None

    def status(self):
        return self.arm.get_status(disable_debug=True)

    def home(self, timeout_s=90):
        """連上序列埠會讓控制器重置，要先解鎖、回原點，和 5174 首頁的「初始化」相同。"""
        self.arm.send_msg("$X", wait_ok=False, wait_idle=False)
        time.sleep(0.5)
        self.arm.send_msg("$H", wait_ok=False, wait_idle=False)
        time.sleep(1.0)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                state = str(self.status().state).lower()
            except Exception:
                state = ""
            if "idle" in state:
                break
            time.sleep(0.3)
        else:
            raise SystemExit(f"{self.name} 手臂回原點超過 {timeout_s} 秒還沒完成，請檢查手臂。")
        self.arm.send_msg("M20", wait_ok=False, wait_idle=False)
        self.arm.send_msg("G90", wait_ok=False, wait_idle=False)
        time.sleep(0.3)

    def move(self, x, y, z, speed, label=""):
        """送出直線移動，自己等手臂真的到位（有時間上限）。

        不用套件的 wait_ok：序列埠回覆偶爾會亂掉（兩段狀態黏在一起），
        「ok」被吃掉時套件會永遠等下去（2026-12-01 實際卡住過）。
        改成：送出後查狀態，直到 Idle 而且位置離目標 1 mm 內；超過時間就停下這支手臂。
        """
        cmd = f"M20 G90 G1 X{x:.3f} Y{y:.3f} Z{z:.3f} F{int(speed)}"
        start = self._last_target
        self.arm.send_msg(cmd, wait_ok=False, wait_idle=False)
        distance = math.dist(start, (x, y, z)) if start else 400.0
        self._wait_at((x, y, z), distance, speed, label)

    def move_path(self, points, speed, label=""):
        """一次送出多段直線（升起→繞外圈→盒子），只等最後一點到位，手臂可以連續走不必每段停。

        每段送出後等待有時限的「ok」回覆，最後再確認手臂到位。
        """
        if not points:
            return
        if len(points) == 1:
            return self.move(*points[0], speed, label)
        distance, last = 0.0, self._last_target
        for x, y, z in points:
            segment = math.dist(last, (x, y, z)) if last else 400.0
            sent = self.arm.send_msg(f"M20 G90 G1 X{x:.3f} Y{y:.3f} Z{z:.3f} F{int(speed)}", wait_ok=False, wait_idle=False)
            ack_timeout = max(1.5, 2 * segment * 60 / speed + 0.5)
            if sent is False or not self._wait_queued(label, ack_timeout):
                raise RuntimeError(f"{label or '移動'} 未收到第 {x:.1f},{y:.1f},{z:.1f} 點的 ok，停止傳送剩餘路線")
            distance += segment
            last = (x, y, z)
        self._wait_at(last, distance, speed, label)

    def _wait_queued(self, label, timeout_s=1.5):
        reader = getattr(getattr(self.arm, "device", None), "serial_device", None)
        if reader is None:
            return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            line = reader.readline(timeout=0.1) or ""
            if "alarm" in line.lower() or "error" in line.lower():
                raise RuntimeError(f"{label or '移動'} 手臂回報錯誤：{line}")
            if any(part.strip().lower() == "ok" for part in line.splitlines()):
                return True
        return False

    def _wait_at(self, target, distance, speed, label):
        x, y, z = target
        deadline = time.time() + distance / (max(float(speed), 60.0) / 60.0) * 2 + 4.0
        time.sleep(0.05)
        while True:
            st = self.status()
            c = st.cartesian
            if "idle" in str(st.state).lower() and math.dist((float(c.x), float(c.y), float(c.z)), (x, y, z)) <= 1.0:
                break
            if time.time() > deadline:
                raise RuntimeError(f"{label or '移動'} 逾時：手臂沒有在時間內到達 ({x:.1f}, {y:.1f}, {z:.1f})，"
                                   f"目前 ({float(c.x):.1f}, {float(c.y):.1f}, {float(c.z):.1f})，狀態 {st.state}")
            time.sleep(0.05)
        self._last_target = (x, y, z)

    def pump_on(self):
        self.arm.pump_suction()

    def pump_off(self):
        self.arm.pump_off()

    def close(self):
        try:
            self.arm.pump_off()
        except Exception:
            pass
        try:
            self.arm.disconnect()
        except Exception:
            pass


# ============================ 共用資料 ============================

class ItemTable:
    """視覺送來的物品資料；收訊執行緒寫入，手臂執行緒讀取。"""

    def __init__(self, cfg, lanes, active_arms):
        self.lock = threading.Lock()
        self.items = {}
        self.belt_speed = float(cfg["belt"]["speed_mm_s"])
        self.speed_tol = float(cfg["belt"].get("speed_tolerance_ratio", 0.15))
        self.use_item_speed = cfg.get("timing", {}).get("use_item_speed", True) is True
        self.item_speed_weight = float(cfg.get("timing", {}).get("item_speed_weight", 0.5))
        self.lane_arm = {lane.id: lane.arm for lane in lanes}
        self.pick_x = {name: a.get("pick_x_mm") for name, a in cfg["arms"].items()}
        self.active_arms = set(active_arms)
        self.last_message = 0.0
        self.on_missed = None

    def handle(self, msg):
        kind = msg.get("type")
        with self.lock:
            self.last_message = time.time()
            if kind == "track":
                self._track(msg)
            elif kind == "gone":
                self._gone(msg)

    def _track(self, msg):
        eid = msg["event_id"]
        item = self.items.get(eid)
        if item is None:
            item = Item(eid, msg.get("lane"), msg.get("product", ""), msg.get("status", "OK"),
                        msg["x_mm"], msg["y_mm"], msg["t"])
            self.items[eid] = item
        if item.state not in ("pending", "assigned"):
            return
        if item.state == "pending" and msg.get("lane"):
            item.lane = msg["lane"]          # 已排定吸取後就不再換道
        if msg.get("status") == "NG":
            item.status = "NG"               # NG 一旦出現就保持
        item.x_mm, item.y_mm, item.t_seen = msg["x_mm"], msg["y_mm"], msg["t"]
        item.measured_speed = msg.get("speed_mm_s")
        item.full_speed = msg.get("speed_full_mm_s")
        item.speed_used, item.speed_source = (
            arrival_speed(self.belt_speed, item.full_speed, int(msg.get("speed_full_n") or 0),
                          float(msg.get("speed_full_span_s") or 0.0), self.speed_tol, item_weight=self.item_speed_weight)
            if self.use_item_speed else (self.belt_speed, "設定"))
        arm = self.lane_arm.get(item.lane)
        pick_x = self.pick_x.get(arm) if arm else None
        self._predict(item, pick_x)

    def _predict(self, item, pick_x):
        item.t_arrive = (predict_arrival(item.x_mm, item.t_seen, float(pick_x), item.speed_used or self.belt_speed)
                         if pick_x is not None else None)
        item.belt_only_arrival = (predict_arrival(item.x_mm, item.t_seen, float(pick_x), self.belt_speed)
                                  if pick_x is not None else None)

    def _gone(self, msg):
        item = self.items.get(msg["event_id"])
        if item is None or item.state != "pending":
            return
        if "status" in msg:                  # 鏡頭看完整件後的最後判定（新版 vision_trigger）
            item.status = msg["status"]
            if msg.get("lane") and msg["lane"] != item.lane:
                item.lane = msg["lane"]
                arm = self.lane_arm.get(item.lane)
                pick_x = self.pick_x.get(arm) if arm else None
                self._predict(item, pick_x)
        if item.status != "NG":
            item.state = "passed"
            return
        arm = self.lane_arm.get(item.lane)
        if arm is not None and arm not in self.active_arms:
            # 這一道歸還沒啟用的手臂（例如左手臂）：只辨識、顯示，不算沒攔到
            item.state, item.reason = "passed", "arm_not_running"
            print(f"[只辨識] {item.lane} {item.product} NG {arm} 手臂未啟用 ID={short_id(item.event_id)}")
            return
        reason = ""
        if arm is None:
            reason = "no_lane"
        elif item.t_arrive is None:
            reason = "pick_x_not_set"
        if reason:
            item.state, item.reason = "missed", reason
            if self.on_missed:
                self.on_missed(item, arm or "-")

    def cleanup(self, older_than_s=120):
        cutoff = time.time() - older_than_s
        with self.lock:
            for eid in [k for k, v in self.items.items()
                        if v.state in ("picked", "missed", "passed") and v.t_seen < cutoff]:
                del self.items[eid]


class Results:
    def __init__(self, mode, render_cfg, upload):
        self.mode = mode
        self.lock = threading.Lock()
        self.rows = []
        self.render_cfg = render_cfg
        self.session = None
        if upload:
            key = os.getenv("DEVICE_API_KEY", "").strip()
            if not key:
                raise SystemExit("要回傳網頁請先設定 DEVICE_API_KEY；只測試可加 --no-upload")
            self.session = requests.Session()
            self.session.headers.update({"x-device-key": key, "Content-Type": "application/json"})

    def add(self, arm, item, result, reason="", **extra):
        row = {"time": now_iso(), "mode": self.mode, "arm": arm, "event_id": item.event_id,
               "lane": item.lane, "product": item.product, "result": result, "reason": reason,
               "measured_speed_mm_s": item.measured_speed, "speed_used": item.speed_used,
               "speed_source": item.speed_source, "full_speed_mm_s": item.full_speed,
               "predicted_arrival": item.t_arrive, "belt_only_arrival": item.belt_only_arrival,
               "x_seen_mm": item.x_mm, "t_seen": item.t_seen}
        row.update(extra)
        with self.lock:
            self.rows.append(row)
        timing = ""
        if "descend_done_s" in extra:      # 每次實際動作時間（12 頁會統計）
            timing = (f" 觸發晚={extra['fire_late_ms']}ms 下降={extra['descend_done_s']}s"
                      f" 一圈={extra['cycle_s']}s 換道={extra.get('lane_change_s', 0)}s"
                      f" 對準偏移={extra.get('align_offset_mm', 0):+}mm"
                      f" 預測速度={item.speed_used or 0:.2f}({item.speed_source or '設定'})"
                      + ("（已到手臂可及或滑道邊界）" if extra.get("align_limited") else ""))
        print(f"[{arm}] {item.lane} {item.product} → {result} {reason}{timing} ID={short_id(item.event_id)} EID={item.event_id}")
        if self.session and self.mode == "live":
            threading.Thread(target=self._upload, args=(item, result), daemon=True).start()

    def _upload(self, item, result):
        rc = self.render_cfg
        payload = {"system_id": rc["system_id"], "event_id": item.event_id, "product": item.product,
                   "status": "NG", "lane": item.lane or "", "robot_result": result,
                   "data_mode": rc["data_mode"], "timestamp": now_iso(), "source": "YOLO"}
        try:
            r = self.session.post(rc["api_url"], json=payload, timeout=(4, 10))
            if not 200 <= r.status_code < 300:
                print(f"[網頁回傳失敗] HTTP {r.status_code}: {r.text[:200]}")
        except requests.RequestException as exc:
            print(f"[網頁回傳失敗] {exc}")

    def save(self):
        with RESULT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=RESULT_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.rows)
        picked = sum(r["result"] == "picked" for r in self.rows)
        missed = sum(r["result"] == "missed" for r in self.rows)
        print(f"吸取 {picked} 件、未攔截 {missed} 件；結果已存到 {RESULT_CSV}")


# ============================ 每支手臂的工作執行緒 ============================

class ArmWorker(threading.Thread):
    def __init__(self, name, acfg, pts, cfg, lanes, table, results, driver, mode, skip_box, stop_event):
        super().__init__(daemon=True, name=f"arm-{name}")
        self.pts = pts
        t = cfg["timing"]
        self.name_ = name
        self.acfg = acfg
        self.table = table
        self.results = results
        self.driver = driver
        self.mode = mode
        self.stage1_motion = mode != "live" or acfg.get("stage1_dry_verified", False)
        self.skip_box = skip_box
        self.stop_event = stop_event
        self.belt_speed = float(cfg["belt"]["speed_mm_s"])
        self.speed_tol = float(cfg["belt"]["speed_tolerance_ratio"])
        self.lead_s = float(t["lead_time_s"])
        self.lock_before_s = float(t["lock_before_s"])
        self.late_tol_s = float(t["late_tolerance_s"])
        self.dwell_s = float(t["vacuum_dwell_s"])
        self.lane_range = {lane.id: (lane.y_min_mm, lane.y_max_mm) for lane in lanes}
        self.scheduler = ArmScheduler(name, lanes, self.lead_s, float(t["lateral_move_s"]),
                                      float(t["tie_window_s"]), self.late_tol_s)
        self.initial_cycle_s = float(t.get("skip_box_cycle_estimate_s", 4.0) if skip_box
                                     else t.get("cycle_estimate_s", 19.0))
        self.cycle_times = {}
        self.error = None

    # ---- 動作 ----
    def _p(self, lane):
        return self.pts["lanes"][lane]

    def _move(self, x, y, z, label, speed=None):
        self.driver.move(x, y, z, speed or self.acfg["travel_speed_mm_min"], label)

    def _travel(self, start, end, z, label):
        """同一高度從 start 到 end；直線太靠近底座時沿外圈繞（dynamic_core.travel_waypoints）。"""
        route = travel_waypoints(start, end)
        for i, (x, y) in enumerate(route):
            self._move(x, y, z, label if i == len(route) - 1 else f"{label}-arc{i + 1}")

    def _path(self, points, label):
        """連續路線：continuous_path 開啟且手臂支援時一次送出，否則逐段走。"""
        if self.stage1_motion and self.acfg.get("continuous_path", False) and hasattr(self.driver, "move_path"):
            self.driver.move_path(points, self.acfg["travel_speed_mm_min"], label)
        else:
            for x, y, z in points:
                self._move(x, y, z, label)

    def go_home(self):
        """啟動時：先升到安全高度，再到內側道等待點。"""
        p, safe = self._p(self.scheduler.home_lane), self.pts["safe_z"]
        if self.mode != "sim":
            st = self.driver.status().cartesian
            z_start = max(float(st.z), safe)
            self._move(st.x, st.y, z_start, "up-start")
            self._travel((float(st.x), float(st.y)), (p["x"], p["y"]), z_start, "travel-start")
        self._move(p["x"], p["y"], safe, "travel-home")
        self._move(p["x"], p["y"], p["hover_z"], "down-hover")

    def change_lane(self, lane):
        p, safe, hover = self._p(lane), self.pts["safe_z"], self._p(lane)["hover_z"]
        if self.acfg.get("lateral_move_at", "safe") == "hover":
            self._move(p["x"], p["y"], hover, "lateral")
        else:
            cur = self._p(self.scheduler.current_lane)
            self._move(cur["x"], cur["y"], safe, "up-lateral")
            self._move(p["x"], p["y"], safe, "lateral")
            self._move(p["x"], p["y"], hover, "down-hover")
        self.scheduler.current_lane = lane

    def cannot_pick(self, product):
        """下降前先確認：知道這個物品的吸取高度，也知道它的收集盒。"""
        if product not in self.pts["products"]:
            return "unknown_product"
        if not self.skip_box and product not in self.pts["boxes"]:
            return "box_not_set"
        return ""

    def align_target(self, lane, item_y):
        """吸盤要對準的手臂 (X, Y)：依鏡頭量到的物品世界 Y 從滑道中心平移。回傳 (x, y, 偏移mm, 是否被限制)。"""
        p = self._p(lane)
        if not self.pts.get("align") or p.get("world_y") is None or item_y is None:
            return p["x"], p["y"], 0.0, False
        x, y, wy, limited = aligned_pick_xy((p["x"], p["y"]), p["world_y"], float(item_y),
                                            self.pts["world_y_slope"], self.lane_range[lane],
                                            self.pts["min_reach_radius_mm"])
        return x, y, round(wy - p["world_y"], 1), limited

    def back_to_centre(self, lane, at):
        p = self._p(lane)
        if math.dist(at, (p["x"], p["y"])) > 0.3:
            self._move(p["x"], p["y"], p["hover_z"], "back-centre")

    def state(self, text, item=None):
        """目前動作（13 展示頁的流程圖用）。"""
        print(f"[{self.name_}] 狀態={text}" + (f" ID={short_id(item.event_id)}" if item is not None else ""))

    def alignment_seconds(self, item):
        p = self._p(item.lane)
        tx, ty, _, _ = self.align_target(item.lane, item.y_mm)
        distance = math.dist((tx, ty), (p["x"], p["y"]))
        if distance <= 0.3:
            return 0.0
        return distance * 60 / self.acfg["travel_speed_mm_min"] + 0.2

    def estimated_cycle_seconds(self, item):
        if self.cannot_pick(item.product) or not speed_ok(item.measured_speed, self.belt_speed, self.speed_tol):
            return math.inf
        return self.cycle_times.get((item.lane, item.product), self.initial_cycle_s)

    def pick_cycle(self, lane, product, at=None, item=None):
        p, safe = self._p(lane), self.pts["safe_z"]
        x, y = at if at is not None else (p["x"], p["y"])
        t0 = time.time()
        self.state("下降吸取", item)
        if self.mode == "live":
            self.driver.pump_on()            # 下降途中就開吸盤，吸住時間和下降重疊
        self._move(x, y, p["pick_z"][product], "down-pick", self.acfg["descend_speed_mm_min"])
        t_down = time.time() - t0
        lift_z = p["hover_z"] if self.skip_box else safe
        belt_dir = self.acfg.get("world_x_slope")
        lift_to = (x, y)
        if self.stage1_motion and self.acfg.get("follow_belt") and belt_dir:
            # 跟著皮帶吸：不原地停（物品會被皮帶拖著磨），吸盤以帶速順著皮帶走，再邊升邊往前
            fx, fy, lx, ly = belt_follow_points(x, y, belt_dir, self.belt_speed * self.dwell_s,
                                                float(self.acfg.get("lift_forward_mm", 10)),
                                                self.pts.get("min_reach_radius_mm", 137))
            feed = self.belt_speed * math.hypot(*belt_dir) * 60
            if math.dist((fx, fy), (x, y)) >= 0.01:
                self._move(fx, fy, p["pick_z"][product], "follow-belt", feed)
                lift_to = (lx, ly)
                forward = math.dist((fx, fy), lift_to)
                if forward >= 0.01:
                    rise = min(8.0, lift_z - p["pick_z"][product])
                    lift_feed = min(self.acfg["travel_speed_mm_min"], feed * math.hypot(forward, rise) / forward)
                    self._move(lx, ly, p["pick_z"][product] + rise, "lift-forward", lift_feed)
        if lift_to == (x, y):
            time.sleep(self.dwell_s)
        self._move(*lift_to, lift_z, "up-safe" if not self.skip_box else "up-hover")
        if self.skip_box:
            self.back_to_centre(lane, lift_to)
        else:
            box = self.pts["boxes"][product]
            self.state("送往收集盒", item)
            # 先確認升到安全高度，再排入同高度的搬運路線。
            route = travel_waypoints(lift_to, (box["x"], box["y"]))
            self._path([(rx, ry, safe) for rx, ry in route], "travel-box")
            self._move(box["x"], box["y"], self.pts["release_z"], "down-release")
            self.state("放入收集盒", item)
            if self.mode == "live":
                self.driver.pump_off()
            self.state("回等待點", item)
            home = self._p(self.scheduler.home_lane)
            route = travel_waypoints((box["x"], box["y"]), (home["x"], home["y"]))
            self._move(box["x"], box["y"], safe, "up-from-box")
            self._path([(rx, ry, safe) for rx, ry in route], "travel-home")
            self._move(home["x"], home["y"], home["hover_z"], "down-hover")
            self.scheduler.current_lane = self.scheduler.home_lane
        return t_down, time.time() - t0

    # ---- 主迴圈 ----
    def run(self):
        try:
            self.go_home()
            print(f"[{self.name_}] 已在 {self.scheduler.home_lane} 上方等待")
            self.state("等待中")
            while not self.stop_event.is_set():
                with self.table.lock:
                    job, missed = self.scheduler.next_job(self.table.items.values(), time.time(),
                                                          cycle_s=self.estimated_cycle_seconds,
                                                          return_home=not self.skip_box, prepare_s=0.35,
                                                          alignment_s=self.alignment_seconds)
                for item in missed:
                    self.results.add(self.name_, item, "missed", item.reason)
                if job is None:
                    time.sleep(0.01)
                    continue
                self.execute(job)
                self.state("等待中")
        except Exception as exc:  # 任何錯誤都停下這支手臂，不繼續亂動
            self.error = exc
            print(f"[{self.name_}] 發生錯誤，此手臂停止：{exc}")
            self.stop_event.set()

    def execute(self, job):
        item = job.item
        reason = self.cannot_pick(item.product)
        if reason:                           # 不知道吸多低或放哪個盒子：不動手臂
            with self.table.lock:
                item.state, item.reason = "missed", reason
            self.results.add(self.name_, item, "missed", reason)
            return
        lane_change_s = 0.0
        self.state("排定吸取", item)
        if job.lane != self.scheduler.current_lane:
            t_lane = time.time()
            self.change_lane(job.lane)
            lane_change_s = time.time() - t_lane
        # 對準物品：在等待高度先平移到物品正上方，下降仍是垂直的，時間不變
        with self.table.lock:
            item_y = item.y_mm
        tx, ty, offset_mm, limited = self.align_target(job.lane, item_y)
        p_lane = self._p(job.lane)
        if math.dist((tx, ty), (p_lane["x"], p_lane["y"])) > 0.3:
            self.state("對準物品", item)
            self._move(tx, ty, p_lane["hover_z"], "align")
        self.state("等待到達", item)
        # 鏡頭還看得到時，持續用最新位置修正下降時間；接近時鎖定（手臂會擋住鏡頭）
        while True:
            with self.table.lock:
                fire_at = item.t_arrive - self.lead_s
                measured = item.measured_speed
            now = time.time()
            if now >= fire_at - self.lock_before_s or self.stop_event.is_set():
                break
            time.sleep(0.01)
        if self.stop_event.is_set():
            return
        reason = ""
        if fire_at + self.late_tol_s < time.time():
            reason = "too_late"
        elif not speed_ok(measured, self.belt_speed, self.speed_tol):
            reason = "speed_mismatch"
        if reason:
            with self.table.lock:
                item.state, item.reason = "missed", reason
            self.results.add(self.name_, item, "missed", reason)
            self.back_to_centre(job.lane, (tx, ty))
            return
        sleep_until(fire_at)
        fire_actual = time.time()
        t_down, cycle = self.pick_cycle(job.lane, item.product, at=(tx, ty), item=item)
        self.cycle_times[(job.lane, item.product)] = cycle + 0.5
        with self.table.lock:
            item.state = "picked"
        self.results.add(self.name_, item, "picked",
                         predicted_arrival=round(item.t_arrive, 3), fire_planned=round(fire_at, 3),
                         fire_actual=round(fire_actual, 3),
                         fire_late_ms=round((fire_actual - fire_at) * 1000, 1),
                         descend_done_s=round(t_down, 3), cycle_s=round(cycle, 3),
                         lane_change_s=round(lane_change_s, 3),
                         align_offset_mm=offset_mm, align_limited=limited)


# ============================ 啟動檢查 ============================

def arm_points(name, acfg, lanes, cfg):
    """空跑/實吸前檢查並換算點位；有缺就拒絕啟動。"""
    lane_ids = [lane.id for lane in lanes if lane.arm == name]
    products = cfg["vision"]["products"]
    missing = [key for key in ("port", "pick_x_mm") if acfg.get(key) is None]
    try:
        pts, more = resolve_arm_points(acfg, lane_ids, products)
    except ValueError as exc:
        raise SystemExit(f"{name} 手臂高度設定有誤：{exc}")
    missing += more
    if missing:
        raise SystemExit(f"{name} 手臂還有參數沒填：{', '.join(missing)}（請先完成量測，填入 config.json）")
    return pts


def print_plan(name, acfg, pts, cfg, skip_box):
    print(f"\n===== {name} 手臂（{acfg['port']}）=====")
    print(f"吸取點世界 X = {acfg['pick_x_mm']} mm，帶速 {cfg['belt']['speed_mm_s']} mm/s，"
          f"提前量 {cfg['timing']['lead_time_s']} s")
    print(f"  安全 Z={pts['safe_z']:.2f}  放開 Z={pts['release_z']:.2f}")
    for lane, p in pts["lanes"].items():
        print(f"  {lane}: X={p['x']} Y={p['y']}  皮帶面 Z={p['belt_z']:.2f}  等待 Z={p['hover_z']:.2f}  "
              + "  ".join(f"吸 {name} Z={z:.2f}" for name, z in p["pick_z"].items()))
    if not skip_box:
        for product in pts["products"]:
            box = pts["boxes"].get(product)
            print(f"  {product} 收集盒: " + (f"X={box['x']} Y={box['y']}" if box else "未設定 → 此物品的瑕疵品不吸，記成未攔截"))


def receiver(table, host, port, stop_event):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    sock.settimeout(0.2)
    while not stop_event.is_set():
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            continue
        try:
            table.handle(json.loads(data.decode("utf-8")))
        except (ValueError, KeyError) as exc:
            print(f"[收訊] 略過格式錯誤的資料：{exc}")
    sock.close()


def main():
    parser = argparse.ArgumentParser(description="手臂動態吸取")
    parser.add_argument("--mode", choices=["sim", "dry", "live"], required=True)
    parser.add_argument("--arm", choices=["right", "left", "both"], default=None,
                        help="預設：config 裡 enabled 的手臂")
    parser.add_argument("--config", default=None)
    parser.add_argument("--skip-box", action="store_true", help="吸取後不去收集盒，直接回等待高度（校正提前量用）")
    parser.add_argument("--no-upload", action="store_true", help="不把吸取結果回傳網頁")
    parser.add_argument("--duration", type=float, default=None, help="執行幾秒後自動結束（測試用）")
    parser.add_argument("--home", action="store_true", help="連上手臂後先解鎖、回原點（連線會重置控制器）")
    parser.add_argument("--yes", action="store_true", help="已在 5174 網頁勾選安全確認，不再詢問 yes")
    parser.add_argument("--stop-file", default=None, help="這個檔案出現時正常停止（5174 網頁的停止按鈕用）")
    args = parser.parse_args()
    stop_file = Path(args.stop_file) if args.stop_file else None

    cfg = load_config(args.config)
    lanes = lanes_from_config(cfg)
    if args.arm in (None, "both"):
        names = [n for n, a in cfg["arms"].items() if a.get("enabled") or args.arm == "both"]
    else:
        names = [args.arm]
    if not names:
        raise SystemExit("沒有啟用的手臂")

    points = {}
    if args.mode != "sim":
        for n in names:
            points[n] = arm_points(n, cfg["arms"][n], lanes, cfg)
            print_plan(n, cfg["arms"][n], points[n], cfg, args.skip_box)
        print("\n動作：等待點 →（時間到）下降" + ("（開吸盤）" if args.mode == "live" else "（不開吸盤）")
              + (" → 回等待高度" if args.skip_box else " → 收集盒 → 回內側等待點"))
        if args.yes:
            print("已在網頁確認：輸送帶上沒有手、手臂範圍淨空、實體急停在手邊。")
            answer = "yes"
        else:
            answer = input("確認：輸送帶上沒有手、手臂範圍淨空、實體急停在手邊。輸入 yes 開始：")
        if answer.strip().lower() not in ("yes", "y"):
            print("已取消，沒有送出任何指令。")
            return
    elif any(cfg["arms"][n].get("pick_x_mm") is None for n in names):
        print("提醒：有手臂的 pick_x_mm 尚未填，該手臂的物品算不出到達時間。")

    stop_event = threading.Event()
    table = ItemTable(cfg, lanes, names)
    results = Results(args.mode, cfg["render"], upload=(args.mode == "live" and not args.no_upload
                                                        and cfg["render"].get("enabled", True)))
    table.on_missed = lambda item, arm: results.add(arm, item, "missed", item.reason)

    drivers, workers = [], []
    try:
        for n in names:
            acfg = cfg["arms"][n]
            if args.mode == "sim":
                points[n] = sim_points([lane.id for lane in lanes if lane.arm == n], cfg["vision"]["products"])
                driver = SimArm(n, cfg["timing"])
            else:
                if (args.mode == "live" and not acfg.get("stage1_dry_verified", False)
                        and (acfg.get("follow_belt") or acfg.get("continuous_path"))):
                    print(f"[{n}] 待完整路線空跑確認，這次實吸使用原地吸取及逐段搬運。")
                driver = RealArm(n, acfg["port"])
                if args.home:
                    print(f"[{n}] 回原點中…（約 20～40 秒）")
                    driver.home()
                    print(f"[{n}] 回原點完成")
                st = driver.status()
                if "idle" not in str(st.state).lower():
                    raise SystemExit(f"{n} 手臂狀態是 {st.state}，不是 Idle。請先在 5174 首頁初始化、回 H。")
                if not all(abs(float(getattr(st.cartesian, k))) <= 0.5 for k in ("a", "b", "c")):
                    raise SystemExit(f"{n} 手臂 A/B/C 不是 0（吸盤不是垂直向下），請先恢復垂直姿態。")
            drivers.append(driver)
            workers.append(ArmWorker(n, acfg, points[n], cfg, lanes, table, results, driver,
                                     args.mode, args.skip_box, stop_event))

        threading.Thread(target=receiver, args=(table, cfg["link"]["host"], int(cfg["link"]["port"]),
                                                stop_event), daemon=True).start()
        for w in workers:
            w.start()
        print(f"\n[{args.mode}] 開始等待視覺資料（UDP {cfg['link']['port']}）。按 Ctrl+C 結束。")
        last_warn = 0.0
        t_start = time.time()
        while not stop_event.is_set():
            time.sleep(0.5)
            if args.duration and time.time() - t_start > args.duration:
                break
            if stop_file is not None and stop_file.exists():
                print("收到網頁停止指令，停止中…")
                break
            table.cleanup()
            if time.time() - table.last_message > 3 and time.time() - last_warn > 10:
                print("…還沒收到視覺資料，請確認 vision_trigger.py 已執行")
                last_warn = time.time()
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，停止中…")
    finally:
        stop_event.set()
        for w in workers:
            w.join(timeout=30)
        for d in drivers:
            d.close()
        results.save()


def sim_points(lane_ids, products):
    """模擬模式用的假座標（只用來跑流程，不會送到手臂）。"""
    return {"safe_z": 150, "release_z": 140, "products": list(products),
            "lanes": {lane: {"x": 200, "y": 0, "belt_z": 50, "hover_z": 90,
                             "pick_z": {product: 65 for product in products}} for lane in lane_ids},
            "boxes": {product: {"x": 0, "y": 200} for product in products}}


if __name__ == "__main__":
    main()
