"""動態運轉：把 08 的手臂程式與辨識程式接起來跑。08 的檔案不改，只在外面補這些：
  左右臂各自的提前量；輸送帶當定速，鏡頭測速只留作參考；一支手臂停了另一支照做；
  結束時手臂先做完手上這件、鏡頭最後關；每一步、每一件都留紀錄給工作台與展示網。
"""

import json
import math
import sys
import threading
import time
import types
from pathlib import Path

import eyes
import geo
import simworld
import store as files
from arms import ArmError, PickDriver

if str(files.PICKING) not in sys.path:
    sys.path.insert(0, str(files.PICKING))
try:
    import requests  # noqa: F401
except ImportError:  # 08 只有上傳網頁才用得到；V4 不上傳
    class _NoRequests(types.ModuleType):
        def __getattr__(self, name):
            if name == "RequestException":
                return OSError
            raise AttributeError(name)
    sys.modules["requests"] = _NoRequests("requests")
import arm_picker  # noqa: E402
import dynamic_core  # noqa: E402

END_LIMIT = 45.0
PAIR_X = {"L3": 725.0, "L4": 1140.0}  # 右臂雙道：第 3 道先吸、第 4 道在下游再吸（世界 X，mm）。舊版現場點動到過 722、1150；隔越開，兩件並排才越來得及
TRY = 0.6  # 路程是估的：差這幾秒以內還是過去試，真的來不及才算沒攔到
CLEAR = 170.0  # 雙道抄近路時離底座至少多遠，mm
SILENT = 6.0  # 辨識幾秒沒消息就收：畫面停了，手臂不能照舊資料繼續夾
KEEP = 400  # 記憶體裡留幾件；更早的只留在統計裡
RECENT = 24
PLAN, DOWN, CARRY, DROP, BACK, IDLE = "排定吸取", "下降吸取", "送往收集盒", "放入收集盒", "回等待點", "等待中"
VERDICT = {"OK": "good", "NG": "defect", "UNDECIDED": "unknown"}
COUNT = {"good": "ok", "defect": "ng", "unknown": "unknown"}


def points_of(config, arm):
    """08 自己的檢查：點位、高度有缺就不啟動。"""
    try:
        return arm_picker.arm_points(arm, config["arms"][arm], dynamic_core.lanes_from_config(config), config)
    except (SystemExit, ValueError) as error:
        raise geo.Refused("not-calibrated", detail=str(error)) from None


class Table(arm_picker.ItemTable):
    """輸送帶是定速，鏡頭測的速度會跳：不拿它跳過物品，也不拿它改到達時間。
    設定檔已經關掉（store.fill），這裡再把測速拿掉一次，設定檔被改回去也一樣。"""

    def _track(self, msg):
        super()._track({**msg, "speed_mm_s": None, "speed_full_mm_s": None, "speed_full_n": 0, "speed_full_span_s": 0.0})


def fits(x, y, heights):
    """吸盤朝下，這個位置的每一個高度都伸得到。"""
    for z in heights:
        pose = geo.solve_down(x, y, z)
        if not geo.reachable(pose) or math.dist(geo.tip_of(pose).values(), (x, y, z)) > 2:
            return False
    return True


def pair_points(config):
    """雙道時右臂第 3、4 道的吸取位置：{道: (世界 X, 手臂 x, 手臂 y)}，滑道正中，用這一組自己的換算沿皮帶移過去。
    伸不到就往平常的吸取點靠，靠太多還是伸不到就不啟動。"""
    row, spots = config["arms"]["right"], {}
    heights, side = row["heights_above_belt_mm"], row["world_y_slope"]
    for lane, want in PAIR_X.items():
        at, back = row["lanes"][lane], 5.0 if want < row["pick_x_mm"] else -5.0
        levels = [at["belt_z"] + up for up in (min(heights["pick"].values()), heights["hover"], heights["safe"])]
        for step in range(13):
            x = want + back * step
            px, py = (round(at[axis] + slope * (x - row["pick_x_mm"]), 3) for axis, slope in zip("xy", row["world_x_slope"]))
            if math.hypot(px, py) >= row["min_reach_radius_mm"] and all(fits(px + side[0] * off, py + side[1] * off, levels) for off in (0, 10)):
                spots[lane] = (x, px, py)
                break
        else:
            raise geo.Refused("pair-reach", detail=lane)
    return spots


class PairTable(Table):
    """lines：雙道時每一道自己的吸取位置，到達時間各算各的；單件是空的。extra：第 4 道再多提前幾秒。"""
    extra, lines = 0.0, {}

    def set_lines(self, lines, extra):
        """要先拿著 lock。換單件、雙道：還沒吸的重算到達時間。"""
        self.lines, self.extra = lines, extra
        for item in self.items.values():
            if item.state in ("pending", "assigned") and item.t_arrive is not None:
                self._predict(item, self.pick_x[self.lane_arm[item.lane]])

    def _predict(self, item, pick_x):
        super()._predict(item, self.lines.get(item.lane, pick_x))
        if item.lane == "L4" and item.t_arrive is not None:
            item.t_arrive -= self.extra

    def set_extra(self, extra):
        """要先拿著 lock。離開鏡頭的物品不會再重算，直接補上差的。"""
        for item in self.items.values():
            if item.lane == "L4" and item.t_arrive is not None and item.state in ("pending", "assigned"):
                item.t_arrive += self.extra - extra
        self.extra = extra


class Skip(Exception):
    """輪到要下降時才發現不該夾了。"""


class Stop:
    """每支手臂自己的停止。已經下降去吸的那一件要做完；還在等的不算，馬上停。"""

    def __init__(self):
        self.asked = threading.Event()
        self.holding = False

    def set(self):
        self.asked.set()

    def is_set(self):
        return self.asked.is_set() and not self.holding


class Worker(arm_picker.ArmWorker):
    def __init__(self, arm, config, points, lanes, table, results, driver, mode, skip_box, lead, on_state, cycle=None):
        row = config["arms"][arm]
        if driver is not None:
            driver.transfer = row["travel_speed_mm_min"]
        row = {**row, "travel_speed_mm_min": min(3000, row["travel_speed_mm_min"])}  # 對準要多久也照真的會走的速度估
        super().__init__(arm, row, points, config, lanes, table, results, driver, mode, skip_box, Stop())
        self.lead_s = self.scheduler.lead_s = float(lead)
        self.side = 0.0  # 左右微調，mm；正的往 Y＋（離開右側鐵邊）
        self.on_state = on_state
        if cycle and not skip_box:
            self.initial_cycle_s = float(cycle) + 0.5
        self.after_move = None
        self.job = None  # 手上排到的那一件

    def state(self, text, item=None):
        self.on_state(self.name_, text, item)

    def align_target(self, lane, item_y):
        """鏡頭算的位置再加人調的左右。加了會離底座太近，就照原來的。"""
        x, y, offset, limited = super().align_target(lane, item_y)
        if not self.side or not self.pts.get("align"):
            return x, y, offset, limited
        nx, ny = (at + slope * self.side for at, slope in zip((x, y), self.pts["world_y_slope"]))
        if (nx * nx + ny * ny) ** 0.5 < self.pts["min_reach_radius_mm"]:
            return x, y, offset, True
        return round(nx, 2), round(ny, 2), round(offset + self.side, 1), limited

    def execute(self, job):
        self.job = job
        try:
            super().execute(job)
        except Skip as why:
            item, spot = job.item, self._p(job.lane)
            with self.table.lock:
                item.state, item.reason = "missed", str(why)
            self.results.add(self.name_, item, "missed", str(why))
            if not self.stop_event.is_set():
                self._move(spot["x"], spot["y"], spot["hover_z"], "back-centre")
        finally:
            self.job = None

    def pick_cycle(self, lane, product, at=None, item=None):
        """下降前最後再看一次：按了結束就不下去；電腦睡著、時間跳掉而過了時間，也不下去。"""
        if item is not None:
            if self.stop_event.asked.is_set():
                raise Skip("stopped")
            if time.time() > item.t_arrive - self.lead_s + self.late_tol_s:
                raise Skip("too_late")
        self.stop_event.holding = True
        try:
            return super().pick_cycle(lane, product, at=at, item=item)
        finally:
            self.stop_event.holding = False

    def _move(self, x, y, z, label, speed=None):
        super()._move(x, y, z, label, speed)
        if self.after_move:
            self.after_move(label)


class PairWorker(Worker):
    """右臂雙道：第 3 道吸完、放好，有第 4 道的就直接過去等；沒有就回第 3 道。單獨一件照樣吸。
    原地吸、不跟著皮帶走；高處平著的路線一次送出。空跑和實吸走同一條路。
    放好後直接開到下一件的正上方，不先到滑道中間再對準（舊版就是這樣，並排才趕得上）。"""
    goal = None  # (道, x, y)：現在等在哪一件的正上方；None 是滑道中間

    def __init__(self, arm, config, points, *args, **kwargs):
        spots = pair_points(config)
        points = {**points, "lanes": {lane: {**p, "x": spots[lane][1], "y": spots[lane][2]} for lane, p in points["lanes"].items()}}
        super().__init__(arm, config, points, *args, **kwargs)
        self.acfg = {**self.acfg, "follow_belt": False, "continuous_path": True, "lateral_move_at": "safe"}
        self.stage1_motion, self.base, self.scheduler.home_lane, self.scheduler.current_lane = True, "L3", "L3", "L3"
        self.pairs, self.straight, self.at = 0, False, self._xy("L3")  # 做完幾組；這一趟是不是直接去第 4 道
        self.scheduler.lateral_s = self.trip(self._xy("L3"), "L4", self.pts["safe_z"] - self._p("L3")["hover_z"]) + 0.8
        plain = self.scheduler.next_job
        self.scheduler.next_job = lambda items, now, **more: plain(items, now, **{**more, "prepare_s": 1.0})  # 早一點到位等

    def _p(self, lane):
        spot = super()._p(lane)
        return {**spot, "x": self.goal[1], "y": self.goal[2]} if self.goal and self.goal[0] == lane else spot

    def _xy(self, lane):
        return self._p(lane)["x"], self._p(lane)["y"]

    def align_target(self, lane, item_y):
        """雙道的位置離底座比較遠：物品太靠滑道邊、伸不到時，往滑道中間收到伸得到為止。"""
        goal, self.goal = self.goal, None  # 一律從滑道中間算起
        try:
            return self._aligned(lane, item_y)
        finally:
            self.goal = goal

    def _aligned(self, lane, item_y):
        x, y, offset, limited = super().align_target(lane, item_y)
        p, (cx, cy) = self._p(lane), self._xy(lane)
        away, heights = math.dist((x, y), (cx, cy)), (min(p["pick_z"].values()), p["hover_z"], self.pts["safe_z"])
        keep = away
        while keep > 0 and not fits(cx + (x - cx) * keep / away, cy + (y - cy) * keep / away, heights):
            keep, limited = max(0.0, keep - 1.0), True
        if keep == away:
            return x, y, offset, limited
        return round(cx + (x - cx) * keep / away, 2), round(cy + (y - cy) * keep / away, 2), round(offset * keep / away, 1), limited

    @staticmethod
    def short(start, points):
        """中間的點能直接跨過去又不靠近底座的，就不停在那裡。"""
        here, left, made = start, list(points), []
        while left:
            far = next((i for i in range(len(left) - 1, 0, -1) if dynamic_core.segment_min_radius(here[:2], left[i][:2]) >= CLEAR), 0)
            here, left = left[far], left[far + 1:]
            made.append(here)
        return made

    def _move(self, x, y, z, label, speed=None):
        super()._move(x, y, z, label, speed)
        self.at = (x, y)

    def _path(self, points, label):
        super()._path(self.short(self.at, points), label)
        self.at = points[-1][:2]

    def trip(self, start, lane, rise):
        """從 start 上升 rise、平著過去、再下到等待高度，大約幾秒。"""
        path = [start, *self.short(start, dynamic_core.travel_waypoints(start, self._xy(lane)))]
        level = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
        fast = min(4800.0, getattr(self.driver, "transfer", None) or self.acfg["travel_speed_mm_min"])
        return level * 60 / fast + (rise + self.pts["safe_z"] - self._p(lane)["hover_z"]) * 60 / self.acfg["travel_speed_mm_min"] + 0.6

    def next_lane(self, start, rise):
        """接下來去哪一道等哪一件：最早到、又來得及的。都沒有就回第 3 道。"""
        if self.stop_event.asked.is_set():
            return self.base, None
        now = time.time()
        with self.table.lock:
            waiting = sorted((item for item in self.table.items.values() if item.state == "pending" and item.status == "NG" and item.lane in PAIR_X and item.t_arrive is not None), key=lambda item: item.t_arrive)
        for item in waiting:
            need = 0.0 if not rise and item.lane == self.scheduler.current_lane else self.trip(start, item.lane, rise)  # 已經等在那一道
            if now + need <= item.t_arrive - self.lead_s + self.late_tol_s + TRY:
                return item.lane, item
        return self.base, None

    def state(self, text, item=None):
        if text == BACK and item is not None:
            box = self.pts["boxes"][item.product]
            self.goal = None
            lane, coming = self.next_lane((box["x"], box["y"]), self.pts["safe_z"] - self.pts["release_z"])
            self.scheduler.home_lane = lane
            if coming is not None:
                self.goal = (lane, *self.align_target(lane, coming.y_mm)[:2])
            self.straight = item.lane == "L3" and self.scheduler.home_lane == "L4"
        elif text == IDLE:
            now, self.scheduler.home_lane = self.scheduler.current_lane, self.base
            if now != self.base and not self.stop_event.asked.is_set() and self.next_lane(self.at, 0.0)[0] == self.base:
                self.change_lane(self.base)  # 那一道沒有要吸的了，回平常等的地方
        super().state(text, item)

    def pick_cycle(self, lane, product, at=None, item=None):
        after = self.straight and lane == "L4"
        self.straight = False
        got = super().pick_cycle(lane, product, at=at, item=item)
        self.pairs += after
        return got

    def back_to_centre(self, lane, at):
        self.goal = None
        super().back_to_centre(lane, at)

    def change_lane(self, lane):
        """兩道的吸取位置差 415 mm：一定先升到安全高度再過去。"""
        here, safe = self.at, self.pts["safe_z"]
        self.goal = None
        self._move(*here, safe, "up-lateral")
        self._path([(x, y, safe) for x, y in dynamic_core.travel_waypoints(here, self._xy(lane))], "travel-home")
        self._move(*self._xy(lane), self._p(lane)["hover_z"], "down-hover")
        self.scheduler.current_lane = lane


class Results:
    def __init__(self, on_result):
        self.on_result = on_result

    def add(self, arm, item, result, reason="", **extra):
        self.on_result(arm, item, result, reason, extra)


def one_cycle(link, config, arm, lane, product, at, live, on_state=lambda *_: None, after_move=None, speed=None):
    """不靠鏡頭的一整圈：第 5 關夾一件、第 7 關量時間。回傳 (下降幾秒, 一圈幾秒)。"""
    if speed is not None:
        row = config["arms"][arm]
        row["travel_speed_mm_min"], row["descend_speed_mm_min"] = min(row["travel_speed_mm_min"], speed * 60), min(row["descend_speed_mm_min"], speed * 60)
    points, lanes = points_of(config, arm), dynamic_core.lanes_from_config(config)
    worker = Worker(arm, config, points, lanes, None, None, PickDriver(link), "live" if live else "dry", False, 1.0, on_state)
    if live:
        worker.stage1_motion = False  # 皮帶停著：原地吸、逐段搬
    worker.go_home()
    if lane != worker.scheduler.current_lane:
        worker.change_lane(lane)
    spot = worker._p(lane)
    if at is not None:
        worker._move(at[0], at[1], spot["hover_z"], "align")
    worker.after_move = after_move
    got = worker.pick_cycle(lane, product, at=at)
    worker.after_move = None
    here = link.xyz
    worker._move(here["x"], here["y"], points["safe_z"], "up-safe")
    return got


class Run:
    """一次運轉。snapshot() 是工作台與展示網都在讀的那一包。"""

    def __init__(self, run_id, folder, config, mode, to_box, live, lead, links, cycles, world_file=None, on_close=lambda run: None, gap_of=None, truth_of=None, y_shift=0.0, sense=None, arms=geo.ARMS, side=None, pair=None):
        self.id, self.folder, self.config, self.mode, self.to_box, self.live = run_id, Path(folder), config, mode, to_box, live
        self.links, self.lead, self.on_close, self.gap_of, self.truth_of = links, lead, on_close, gap_of, truth_of
        self.active = tuple(arms) if mode != "check" else ()  # 這次會動的手臂；沒列到的完全不動
        self.abort = threading.Event()  # 還在載入辨識時按了結束
        self.total, self.numbers = 0, {}  # 看過幾件；{編號: 物品代號}
        self.sense = sense  # 模擬「鏡頭測速不準」用
        self.lock = threading.RLock()
        self.started, self.ended, self.ending = time.time(), None, False
        self.items, self.order = {}, []
        self.counts = {"ok": 0, "ng": 0, "unknown": 0}
        self.arms = {arm: {"done": 0, "missed": 0} for arm in geo.ARMS}
        self.boxes = {f"{arm}.{product}": 0 for arm in geo.ARMS for product in geo.PRODUCTS}
        self.missed, self.issues, self.errors = {}, [], {}
        self.done = threading.Event()
        self.shift = y_shift  # 這一組的 Y 差鐵邊外緣多少；畫面一律從鐵邊量
        self.delay_next = False
        self.log = []
        self.belt = float(config["belt"]["speed_mm_s"])
        self.all, self.cycles, self.switching, self.switched = tuple(arms), cycles, False, False  # 換過模式沒有
        self.workers, lanes = {}, dynamic_core.lanes_from_config(config)
        self.lane_arm = {lane.id: lane.arm for lane in lanes}
        self.pair = pair if "right" in self.active else None  # None：單件；數字：右臂雙道，第 4 道多提前幾秒
        self.table = PairTable(config, lanes, self.active or geo.ARMS)
        self.table.set_lines(self._lines(self.pair), float(self.pair or 0))
        self.table.on_missed = lambda item, arm: self._result(arm, item, "missed", item.reason, {})
        self._set_side(side or {})
        self.workers = {arm: self._worker(arm, live, to_box, self.pair) for arm in self.active}
        self.folder.mkdir(parents=True, exist_ok=True)
        files.write_json(self.folder / "config.json", config)
        self.vision = eyes.Vision(self.folder / "config.json", self.folder, world_file, self._heard, self._vision_gone)

    def _lines(self, pair):
        return {} if pair is None else {lane: spot[0] for lane, spot in pair_points(self.config).items()}

    def _worker(self, arm, live, to_box, pair):
        make = PairWorker if arm == "right" and pair is not None else Worker
        worker = make(arm, self.config, points_of(self.config, arm), dynamic_core.lanes_from_config(self.config), self.table, Results(self._result), PickDriver(self.links[arm]), "live" if live else "dry", not to_box, self.lead[arm], self._state, self.cycles.get(arm))
        worker.side = self.side[arm]
        return worker

    # ---- 運轉中換模式 ----
    def switch(self, mode, live, pair=None):
        """只看、空跑、實吸、右臂雙道互換。要換的手臂做完手上這件才換；鏡頭和辨識不停。"""
        with self.lock:
            if self.ending or self.ended or self.switching:
                raise geo.Refused("busy")
            self.switching = True
        threading.Thread(target=self._switch, args=(mode, live, pair), daemon=True).start()

    def _switch(self, mode, live, pair):
        try:
            active = self.all if mode != "check" else ()
            pair = pair if "right" in active else None
            turned = [arm for arm in self.all if (arm in active) != (arm in self.workers) or (arm in active and (live != self.live or (arm == "right" and (pair is None) != (self.pair is None))))]
            old = [self.workers[arm] for arm in turned if arm in self.workers]
            for worker in old:
                worker.stop_event.set()
            for worker in old:
                worker.join()
            if self.ending or any(worker.error for worker in old):
                return  # 停住了：照「停住」處理，不換
            fresh = {arm: self._worker(arm, live, True, pair) for arm in turned if arm in active}
            lines = self._lines(pair)
            with self.table.lock, self.lock:  # 和其他地方一樣先表、後這一包
                if self.ending:
                    return
                self._hand_over(turned, bool(active))
                self.table.set_lines(lines, float(pair or 0))
                self.table.active_arms = set(active or geo.ARMS)
                self.mode, self.live, self.to_box, self.pair, self.active, self.switched = mode, live, bool(active), pair, active, True
                self.workers = {arm: fresh.get(arm) or self.workers[arm] for arm in active}
                for arm in self.all:
                    self.links[arm].running = arm in active
                for worker in fresh.values():
                    worker.start()
        except Exception as error:  # 沒換成就說出來，照原來的收掉
            print(f"[運轉] 換模式沒成 {error!r}", flush=True)
            self._issue("server", None, "switch-failed")
            threading.Thread(target=self.end, daemon=True).start()
        finally:
            self.switching = False
            self.save()

    def _hand_over(self, turned, moving):
        """換手時皮帶上的物品：排到一半的重新排；換成只看就算沒攔到；只看時已經判定過的不吸。"""
        for item in self.table.items.values():
            arm, row = self.lane_arm.get(item.lane), self.items.get(item.event_id) or {}
            if arm not in turned or item.state not in ("pending", "assigned"):
                continue
            item.state = "pending"
            if not row.get("verdict") or item.status != "NG":
                continue
            if row["arm"] is None:
                item.state = "passed"
            elif not moving:
                item.state, item.reason = "missed", "stopped"
                self._result(arm, item, "missed", "stopped", {})

    # ---- 啟動 ----
    def begin(self):
        """辨識真的看得到畫面了，手臂才開始動。"""
        if not self.vision.wait_ready(abort=self.abort):
            why = " / ".join(self.vision.lines[-3:])
            self.vision.stop()
            self.ended = time.time()
            self.save()
            raise geo.Refused("start-cancelled" if self.abort.is_set() else "vision-failed", detail=why)
        with self.lock:
            if self.abort.is_set():  # 剛好這時按下結束
                self.vision.stop()
                self.ended = time.time()
                raise geo.Refused("start-cancelled")
            self.started = time.time()
        self.save()  # 一開始就留紀錄，後端突然關掉也查得到
        for arm, worker in self.workers.items():
            self.links[arm].running = True
            worker.start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _set_side(self, side):
        self.side = {arm: float(side.get(arm, 0.0)) for arm in geo.ARMS}  # 正的往 Y＋
        for arm, worker in self.workers.items():
            worker.side = self.side[arm]

    def set_lead(self, lead, side=None, extra=None):
        with self.table.lock:  # 排程正在挑下一件時不換
            self.lead = dict(lead)
            if side is not None:
                self._set_side(side)
            if extra is not None and self.pair is not None:
                self.table.set_extra(float(extra))
                self.pair = float(extra)
            for arm, worker in self.workers.items():
                worker.lead_s = worker.scheduler.lead_s = float(lead[arm])
        self.save()

    def t(self, at=None):
        return max(0.0, (at or time.time()) - self.started)

    # ---- 辨識送來的 ----
    def _heard(self, message):
        kind = message["type"]
        if kind == "track" and self.sense:
            message = self.sense(message)
        if kind == "line":
            self.log = [*self.log[-200:], message["text"]]
            lost = eyes.never_clear(message["text"])
            if lost and lost["lane"]:
                with self.lock:
                    if lost["event_id"] not in self.items:  # 剛離開鏡頭；進鏡頭的時間用帶速往回推
                        lane = geo.LANES[lost["lane"]]
                        self._seen({**lost, "t": time.time() - 200 / self.belt, "x_mm": simworld.ENTER_X, "y_mm": (lane[1] + lane[2]) / 2 - self.shift})
                        self._judged(lost)
            return
        with self.lock:
            if kind == "track":
                self._seen(message)
            elif kind == "gone":
                self._judged(message)
        if self.delay_next and kind == "gone" and message["status"] == "NG":  # 模擬：判定太晚才送到手臂
            self.delay_next = False
            threading.Timer(26.0, self.table.handle, (message,)).start()
            return
        self.table.handle(message)

    def _seen(self, m):
        eid, row = m["event_id"], self.items.get(m["event_id"])
        if row is None:
            self.total += 1
            self.numbers[self.total] = eid
            row = self.items[eid] = {"id": self.total, "eid": eid, "product": geo.PRODUCT_OF.get(m["product"], m["product"]), "lane": m["lane"], "y": 0.0, "arm": None,
                                     "seen": {"t": round(self.t(m["t"]), 3), "x": m["x_mm"]}, "judgedAt": None, "verdict": None, "speed": None, "image": None,
                                     "steps": [], "result": None, "reason": None, "resultAt": None, "down": None, "cycle": None, "lateMs": None, "offset": None}
            self.order.append(eid)
            if len(self.order) > KEEP:  # 太早以前的不留在記憶體；件數另外累計，不會少
                old = self.items.pop(self.order.pop(0))
                self.numbers.pop(old["id"], None)
        row["lane"], row["y"] = m["lane"], round(m["y_mm"] + self.shift, 1)
        row["speed_"] = m.get("speed_full_mm_s") or m.get("speed_mm_s")
        row["last_"] = (m["t"], m["x_mm"])

    def _judged(self, m):
        row = self.items.get(m["event_id"])
        if row is None or row["verdict"]:
            return  # 一張完整畫面都沒有的雜訊
        row["lane"], row["arm"] = m["lane"], self.lane_arm.get(m["lane"]) if m["status"] == "NG" and self.lane_arm.get(m["lane"]) in self.workers else None
        row["verdict"], row["judgedAt"], row["speed"] = VERDICT[m["status"]], round(self.t(), 3), round(row.get("speed_") or self.belt, 2)
        row["image"] = f"/api/v4/runs/{self.id}/items/{row['id']}.jpg"
        self.counts[COUNT[row["verdict"]]] += 1
        self.save()

    def _vision_gone(self, code):
        """辨識程式自己沒了：手臂做完手上這件就收。"""
        self._issue("vision", None, "vision-stopped")
        threading.Thread(target=self.end, daemon=True).start()

    # ---- 手臂回報的 ----
    def _state(self, arm, text, item):
        if item is None or text == IDLE:
            return
        with self.lock:
            row = self.items.get(item.event_id)
            if row is None or any(one["name"] == text for one in row["steps"]):
                return
            row["steps"].append({"name": text, "t": round(self.t(), 3)})
            if text == BACK and self.pair is not None and arm == "right":
                row["next"] = self.workers[arm].scheduler.home_lane  # 接著去哪一道等：3D 跟著畫
            if text == BACK and self.live:
                self.boxes[f"{arm}.{row['product']}"] += 1

    def _result(self, arm, item, result, reason, extra):
        now = time.time()
        with self.lock:
            row = self.items.get(item.event_id)
            if row is None or row["result"]:
                return
            row["result"], row["resultAt"], row["reason"] = ("done" if result == "picked" else "missed"), round(self.t(now), 3), reason or None
            if row["result"] == "missed":
                self.missed[reason] = self.missed.get(reason, 0) + 1
            if arm in self.arms:
                self.arms[arm][row["result"]] += 1
            if extra:
                row.update(down=extra["descend_done_s"], cycle=extra["cycle_s"], lateMs=extra["fire_late_ms"], offset=extra["align_offset_mm"])
                if self.gap_of:
                    touch = extra["fire_actual"] + extra["descend_done_s"]
                    row["pick_x_"] = self.table.lines.get(row["lane"]) if arm == "right" and self.pair is not None else None
                    row["gap_"] = self.gap_of(row, touch)
        self.save()

    def _issue(self, key, arm, code):
        with self.lock:
            if not any(one["id"] == key for one in self.issues):
                self.issues.append({"id": key, "arm": arm, "code": code, "t": round(self.t(), 3)})
        self.save()

    def _watch(self):
        """看手臂有沒有自己停掉、結束時等它們停好再關鏡頭。"""
        told, halted, last, beat = set(), [], 0.0, time.time()
        while True:
            alive = False
            for arm, worker in self.workers.items():
                if worker.is_alive():
                    alive = True
                elif worker.error and arm not in told:
                    told.add(arm)
                    link = self.links[arm]
                    lost = link.link != "on" or (isinstance(worker.error, ArmError) and worker.error.code == "arm-lost")
                    self.errors[arm] = str(worker.error)
                    print(f"[運轉] {arm} 停住：{worker.error}", flush=True)
                    if lost:  # 線斷了：另一支做完手上這件，整個收掉
                        threading.Thread(target=self.end, daemon=True).start()
                    else:
                        halted.append(link)  # 另一支照做，畫面要能按結束；收完才說要重新回原點
                    self._issue(f"arm.{arm}", arm, "arm-lost" if lost else "arm-stopped")
            if self.ending and not alive:
                break
            if time.time() - beat > 1.5:  # 閒著等物品的手臂不會自己發現線斷了，要一直問
                beat = time.time()
                self._beat(told)
            if not self.ending and self.vision.alive and time.time() - self.vision.heard > SILENT:
                self._issue("vision", None, "vision-silent")  # 辨識程式還在，但畫面卡住了
                threading.Thread(target=self.end, daemon=True).start()
            self.table.cleanup()
            if time.time() - last > 1:
                last = time.time()
                self.save()
            time.sleep(0.05)
        for arm in self.workers:  # 停在空中的吸盤要關掉；斷線的就不管了
            if self.live and self.links[arm].link == "on":
                try:
                    self.links[arm].blow("off")
                except ArmError:
                    pass
        for link in self.links.values():
            link.running = False
        for link in halted:
            if link.link == "on":
                link.home = "fail"  # 不知道停在哪
                link.changed()
        self.vision.stop()
        with self.lock:
            self._settle()
            self.ended = time.time()
        self.save()
        try:
            self.on_close(self)  # 都收好了才說結束，不然緊接著的下一個動作會被當成還在運轉
        finally:
            self.done.set()

    def _beat(self, told):
        for arm, link in self.links.items():
            worker = self.workers.get(arm)
            if worker is None:
                link.beat()
                continue
            if arm in told or not worker.is_alive() or worker.job is not None:
                continue
            what = link.beat()
            if link.link != "on":
                worker.error = ArmError("arm-lost", "等待時斷線")
                told.add(arm)
                self.errors[arm] = str(worker.error)
                self._issue(f"arm.{arm}", arm, "arm-lost")
                threading.Thread(target=self.end, daemon=True).start()
            elif what == "alarm":  # 等待時報警：這支停下來，_watch 會照「停住」處理
                worker.error = ArmError("move-failed", "等待時報警")
                worker.stop_event.set()

    def _settle(self):
        """都停了還沒有結果的瑕疵：算沒攔到，數字才對得起來。"""
        for eid in self.order:
            row = self.items[eid]
            if row["verdict"] == "defect" and row["arm"] in self.workers and row["result"] is None:
                row["result"], row["resultAt"], row["reason"] = "missed", round(self.t(), 3), "stopped"
                self.missed["stopped"] = self.missed.get("stopped", 0) + 1
                self.arms[row["arm"]]["missed"] += 1

    def end(self, limit=END_LIMIT):
        """做完手上這件就停。回傳有沒有在期限內停好；沒停好也不會先關鏡頭，會繼續等。"""
        with self.lock:
            self.ending = True
        for worker in self.workers.values():
            worker.stop_event.set()
        return self.done.wait(limit)

    # ---- 給畫面 ----
    def image(self, number):
        with self.lock:
            eid = self.numbers.get(number)
        if eid is None:
            return None
        found = sorted((self.folder / "debug_items").glob(f"*/{int(eid.rsplit('-', 1)[-1]):04d}_*.jpg"))
        return found[-1].read_bytes() if found else None

    def snapshot(self, full=False):
        with self.lock:
            now = self.ended or time.time()
            rows = [{k: v for k, v in self.items[eid].items() if not k.endswith("_")} for eid in (self.order if full else self.order[-RECENT:])]
            if self.truth_of:
                for row in rows:
                    row["fake"] = self.truth_of(self.items[row["eid"]], self.live, self.t(now))
            text = json.dumps({
                "run": {"id": self.id, "mode": self.mode, "live": self.live, "toBox": self.to_box, "startedAt": round(self.started * 1000), "endedAt": self.ended and round(self.ended * 1000), "ending": self.ending and self.ended is None, "switching": self.switching},
                "t": round(self.t(now), 3), "rate": 1, "counts": self.counts, "arms": self.arms, "boxes": self.boxes, "missed": self.missed, "items": rows, "issues": self.issues,
                "running": {"vision": self.ended is None and self.vision.alive, "arm": any(w.is_alive() for w in self.workers.values())},
                "quiet": 0 if self.ended else round(max(0.0, time.time() - self.vision.heard), 2),
                "active": list(self.active),
                "values": {"belt": self.belt, "lead": self.lead, "side": self.side, "pair": None if self.pair is None else {"extra": self.pair, "done": self.workers["right"].pairs}, "arm": {arm: {**self._spot(arm), "travel": round(self.config["arms"][arm]["travel_speed_mm_min"] / 60), "down": round(self.config["arms"][arm]["descend_speed_mm_min"] / 60)} for arm in geo.ARMS}},
            }, ensure_ascii=False)
        return json.loads(text)

    def _spot(self, arm):
        """3D 照真的會走的位置畫：吸取點、離皮帶多高。"""
        row = self.config["arms"][arm]
        return {"pickX": row["pick_x_mm"], **({"lines": self.table.lines} if arm == "right" and self.pair is not None else {}), **{key: row["heights_above_belt_mm"][key] for key in ("hover", "safe", "release")}}

    def save(self):
        try:
            files.write_json(self.folder / "show.json", {**self.snapshot(full=False), "errors": dict(self.errors)})  # 手臂為什麼停，留著查
        except OSError:
            pass  # 存不到紀錄不影響手臂


def closed_run(folder):
    """後端重開：上次沒正常收尾的運轉，標成「程式關掉了」。"""
    snap = files.read_json(Path(folder) / "show.json")
    if snap and snap["run"]["endedAt"] is None:
        snap["run"].update(endedAt=round(snap["run"]["startedAt"] + snap["t"] * 1000), ending=False)
        snap["running"], snap["quiet"] = {"vision": False, "arm": False}, 0
        snap["issues"].append({"id": "server", "arm": None, "code": "closed", "t": snap["t"]})
        for row in snap["items"]:
            if row["verdict"] == "defect" and row["arm"] and row["result"] is None:
                row.update(result="missed", resultAt=snap["t"], reason="stopped")
                snap["missed"]["stopped"] = snap["missed"].get("stopped", 0) + 1
                snap["arms"][row["arm"]]["missed"] += 1
        files.write_json(Path(folder) / "show.json", snap)
    return snap
