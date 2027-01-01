"""動態吸取的共用邏輯：讀設定、分道、座標換算、速度估計、到達時間與排隊。

這個檔案不碰相機也不碰手臂，所以可以單獨測試 (test_dynamic_core.py)。
"""

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


# ============================ 設定 ============================

def load_config(path=None):
    path = Path(path) if path else BASE_DIR / "config.json"
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def resolve_path(text):
    p = Path(text)
    return p if p.is_absolute() else (BASE_DIR / p).resolve()


# ============================ 分道 ============================

@dataclass(frozen=True)
class Lane:
    id: str
    arm: str
    y_min_mm: float
    y_max_mm: float
    priority: int  # 0 = 內側，數字越小越先吸


def lanes_from_config(cfg):
    lanes = [Lane(d["id"], d["arm"], float(d["y_min_mm"]), float(d["y_max_mm"]), int(d["priority"]))
             for d in cfg["lanes"]]
    ordered = sorted(lanes, key=lambda lane: lane.y_min_mm)
    for a, b in zip(ordered, ordered[1:]):
        if a.y_max_mm > b.y_min_mm:
            raise ValueError(f"分道 {a.id} 與 {b.id} 範圍重疊，請檢查 config.json")
    return lanes


def lane_for_y(lanes, y_mm):
    """回傳物品中心所在的道；落在停用道或帶子外面時回傳 None。"""
    for lane in lanes:
        if lane.y_min_mm <= y_mm < lane.y_max_mm:
            return lane
    return None


# ============================ 座標換算 ============================

def load_homography(path, device_id=None):
    """讀取 5174 產生的像素→輸送帶 mm 換算矩陣，回傳 (3x3 list, (寬, 高))。

    支援兩種格式：
    - camera_N_homography.json：pixel_to_conveyor_homography
    - overhead_measurement_calibrations.json：devices[device_id].homography
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "pixel_to_conveyor_homography" in data:
        return data["pixel_to_conveyor_homography"], (data.get("image_width"), data.get("image_height"))
    devices = data.get("devices") or {}
    if not devices:
        raise ValueError(f"{path} 裡找不到換算矩陣")
    if device_id is None:
        if len(devices) != 1:
            raise ValueError("換算檔裡有多台相機，請在 config.json 的 camera.device_id 填入俯視鏡頭："
                             + "、".join(devices))
        device_id = next(iter(devices))
    if device_id not in devices:
        raise ValueError(f"換算檔裡沒有相機 {device_id}，可選：" + "、".join(devices))
    device = devices[device_id]
    size = device.get("frame_size") or [None, None]
    return device["homography"], (size[0], size[1])


def pixel_to_world(h, u, v):
    x = h[0][0] * u + h[0][1] * v + h[0][2]
    y = h[1][0] * u + h[1][1] * v + h[1][2]
    w = h[2][0] * u + h[2][1] * v + h[2][2]
    if abs(w) < 1e-12:
        raise ArithmeticError("換算矩陣在這個像素上無效")
    return x / w, y / w


def invert3(m):
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-15:
        raise ArithmeticError("換算矩陣無法反算")
    return [
        [(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
        [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
        [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det],
    ]


# ============================ 速度與到達時間 ============================

class SpeedEstimator:
    """用最近幾筆 (時間, 世界X) 做直線擬合，得到沿帶子方向的速度 (mm/s)。"""

    def __init__(self, window=12):
        self.samples = deque(maxlen=window)

    def add(self, t, x_mm):
        if self.samples and t <= self.samples[-1][0]:
            return
        self.samples.append((t, x_mm))

    def speed(self):
        if len(self.samples) < 4:
            return None
        n = len(self.samples)
        mt = sum(t for t, _ in self.samples) / n
        mx = sum(x for _, x in self.samples) / n
        stt = sum((t - mt) ** 2 for t, _ in self.samples)
        if stt < 1e-9:
            return None
        return sum((t - mt) * (x - mx) for t, x in self.samples) / stt

    def span(self):
        """樣本涵蓋的秒數。"""
        return self.samples[-1][0] - self.samples[0][0] if len(self.samples) > 1 else 0.0


def predict_arrival(x_mm, t_seen, pick_x_mm, speed_mm_s):
    """物品從 x_mm 走到吸取點 pick_x_mm 的預計時間 (time.time() 秒)。"""
    if speed_mm_s is None or speed_mm_s <= 0 or not math.isfinite(speed_mm_s):
        return None
    return t_seen + (pick_x_mm - x_mm) / speed_mm_s


def arrival_speed(belt_speed, item_speed, samples, span_s, tolerance_ratio,
                  min_samples=20, min_span_s=1.0, item_weight=0.5):
    """預測到達用設定帶速和可靠的物品速度加權，樣本不足時沿用設定帶速。

    可靠 = 樣本數、涵蓋秒數都夠，而且和設定帶速差在容許比例內（差太多多半是量錯，不採用）。
    回傳 (速度, 來源)。
    """
    if (item_speed is not None and samples >= min_samples and span_s >= min_span_s
            and item_speed > 0 and math.isfinite(item_speed) and speed_ok(item_speed, belt_speed, tolerance_ratio)):
        weight = min(1.0, max(0.0, item_weight))
        source = {0.0: "設定", 1.0: "物品"}.get(weight, "加權")
        return belt_speed + weight * (item_speed - belt_speed), source
    return float(belt_speed), "設定"


def speed_ok(measured, configured, tolerance_ratio):
    """鏡頭量到的速度是否和固定帶速相符；量不到（樣本不足）時不擋。"""
    if measured is None:
        return True
    return abs(measured - configured) <= configured * tolerance_ratio


# ============================ 繞外圈的搬運路線 ============================

def segment_min_radius(a, b):
    """線段 a→b 離手臂底座中心 (0,0) 最近的距離 (mm)。"""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 < 1e-9 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    return math.hypot(ax + dx * t, ay + dy * t)


def travel_waypoints(start, end, min_radius=160.0, arc_radius=190.0, max_step_deg=45.0):
    """從 start 走到 end（同一高度）要經過的點，最後一點就是 end。

    手臂縮不到底座旁邊（3D 模型：離中心約 140 mm 內到不了）。直線太靠近底座時，
    改走半徑 arc_radius 的外圈，每段仍是直線，段與段之間不超過 max_step_deg 度，
    所以每一段離底座都不會小於 min_radius。
    """
    if segment_min_radius(start, end) >= min_radius:
        return [tuple(end)]
    a0 = math.atan2(start[1], start[0])
    a1 = math.atan2(end[1], end[0])
    sweep = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi          # 走比較短的那一邊
    steps = max(1, math.ceil(abs(math.degrees(sweep)) / max_step_deg))
    radius = max(arc_radius, min_radius / math.cos(math.radians(max_step_deg) / 2) + 1)
    points = [(radius * math.cos(a0 + sweep * i / steps), radius * math.sin(a0 + sweep * i / steps))
              for i in range(steps + 1)]
    route = [(round(x, 2), round(y, 2)) for x, y in points]
    route = [pt for pt in route if math.dist(pt, end) > 3 and math.dist(pt, start) > 3]   # 太近的點不用停
    return route + [tuple(end)]


# ============================ 對準物品實際位置 ============================

def aligned_pick_xy(lane_xy, lane_world_y, item_world_y, slope, y_range, min_radius):
    """依鏡頭量到的物品世界 Y，算出吸盤要對準的手臂 (X, Y)。

    以「已上機確認對準的滑道中心點」為基準，只換算偏移量（世界 Y 每 1 mm 對應手臂 slope[0], slope[1] mm），
    偏移限制在該道範圍內；太靠近底座（手臂縮不到）時往滑道中心收，直到離底座 min_radius 以上。
    回傳 (x, y, 實際用的世界 Y, 是否被限制)。
    """
    lo, hi = y_range
    wy = min(max(item_world_y, lo), hi)
    limited = wy != item_world_y
    d = wy - lane_world_y
    while True:
        x, y = lane_xy[0] + slope[0] * d, lane_xy[1] + slope[1] * d
        if math.hypot(x, y) >= min_radius or abs(d) < 0.5:
            break
        d -= math.copysign(0.5, d)
        limited = True
    return round(x, 2), round(y, 2), round(lane_world_y + d, 2), limited


# ============================ 跟著皮帶吸 ============================

def belt_follow_points(x, y, belt_dir, follow_mm, lift_forward_mm, min_radius):
    """吸盤碰到物品後，沿皮帶方向跟著走 follow_mm，再一邊上升一邊往前 lift_forward_mm。

    belt_dir = 世界 X（皮帶前進方向）每 1 mm 對應的手臂 (dX, dY)。
    回傳 (跟走終點 x, y, 上升終點 x, y)。往前會靠近底座的話（L4 外側），縮短距離到離底座 min_radius 以上。
    """
    dx, dy = belt_dir
    scale = 1.0
    while scale > 0:
        fx, fy = x + dx * follow_mm * scale, y + dy * follow_mm * scale
        lx, ly = x + dx * (follow_mm + lift_forward_mm) * scale, y + dy * (follow_mm + lift_forward_mm) * scale
        if segment_min_radius((x, y), (lx, ly)) >= min_radius:
            break
        scale = round(scale - 0.1, 2)
    if scale <= 0:
        return x, y, x, y
    return round(fx, 2), round(fy, 2), round(lx, 2), round(ly, 2)


# ============================ 形狀完整才判定 ============================

def box_world_size(h, rect):
    """把像素框四個角換成 mm，回傳 (長邊, 短邊)。框是正的矩形，帶子上物品擺正時就是物品的長寬。"""
    x1, y1, x2, y2 = rect
    tl, tr = pixel_to_world(h, x1, y1), pixel_to_world(h, x2, y1)
    bl, br = pixel_to_world(h, x1, y2), pixel_to_world(h, x2, y2)
    side_a = (math.dist(tl, tr) + math.dist(bl, br)) / 2   # 像素水平方向
    side_b = (math.dist(tl, bl) + math.dist(tr, br)) / 2   # 像素垂直方向
    return max(side_a, side_b), min(side_a, side_b)


def touches_edge(rect, area, margin_px):
    """框是否碰到辨識範圍的邊（物品只露出一部分）。area = (x1, y1, x2, y2)。"""
    x1, y1, x2, y2 = rect
    ax1, ay1, ax2, ay2 = area
    return x1 <= ax1 + margin_px or y1 <= ay1 + margin_px or x2 >= ax2 - margin_px or y2 >= ay2 - margin_px


def shape_matches(size_mm, expected_mm, tolerance_ratio, max_tilt_deg=90.0):
    """量到的框 (長, 短) 是否像一整件物品（允許歪放）。

    鏡頭的框是正的矩形：物品歪 θ 度時，框會變成 (L·cosθ + W·sinθ, L·sinθ + W·cosθ)，
    所以逐度試 0～max_tilt_deg，只要某個角度的長、短邊都差在比例內就算完整。
    只露出一半的物品長邊會太短，任何角度都對不上。
    """
    if not expected_mm:
        return True                      # 沒有尺寸資料的物品不擋
    long_e, short_e = max(expected_mm), min(expected_mm)
    long_m, short_m = size_mm
    for deg in range(0, int(max_tilt_deg) + 1):
        t = math.radians(deg)
        a = long_e * math.cos(t) + short_e * math.sin(t)
        b = long_e * math.sin(t) + short_e * math.cos(t)
        box_long, box_short = max(a, b), min(a, b)
        if (abs(long_m - box_long) <= box_long * tolerance_ratio
                and abs(short_m - box_short) <= box_short * tolerance_ratio):
            return True
    return False


def judge(complete_frames, defect_frames, min_complete, min_defect, defect_ratio=0.0):
    """整件跑完後的最後判定，只看形狀完整的畫面。

    - NG：瑕疵畫面至少 min_defect 張，而且佔完整畫面的 defect_ratio 以上（偶爾誤認幾張不算）
    - OK：完整畫面至少 min_complete 張，且不是 NG
    - UNDECIDED：完整畫面不夠，不吸、不算良品
    """
    if defect_frames >= min_defect and defect_frames >= defect_ratio * complete_frames:
        return "NG"
    if complete_frames >= min_complete:
        return "OK"
    return "UNDECIDED"


def find_relink(records, product, lane, x_mm, y_mm, now, belt_speed, tolerance_mm, max_gap_s):
    """追蹤編號換了（同一件被切成兩段）時，找出應該接回去的舊紀錄 key；找不到回傳 None。

    條件：同物品、雙方都有同一個已知道別、
    這一刻沒有被更新、斷掉不超過 max_gap_s，
    而且新位置就在「舊位置 + 帶速 × 經過時間」附近。多個符合時選最接近的。
    """
    if not lane:
        return None
    best, best_err = None, None
    for key, r in records.items():
        dt = now - r["t_last"]
        if r["product"] != product or dt <= 0 or dt > max_gap_s:
            continue
        if r.get("lane") != lane:
            continue
        speed = r.get("speed") or belt_speed
        err = math.hypot(x_mm - (r["x_mm"] + speed * dt), y_mm - r["y_mm"])
        if err <= tolerance_mm and (best_err is None or err < best_err):
            best, best_err = key, err
    return best


# ============================ 物品與排隊 ============================

@dataclass
class Item:
    event_id: str
    lane: str | None
    product: str
    status: str            # OK / NG（NG 一旦出現就保持）
    x_mm: float
    y_mm: float
    t_seen: float
    measured_speed: float | None = None
    speed_used: float | None = None       # 預測到達實際用的速度
    speed_source: str = ""
    t_arrive: float | None = None
    state: str = "pending"  # pending / assigned / picked / missed / passed
    reason: str = ""
    history: list = field(default_factory=list)
    full_speed: float | None = None
    belt_only_arrival: float | None = None


@dataclass
class Job:
    item: Item
    lane: str
    fire_at: float


class ArmScheduler:
    """一支手臂的排隊規則。

    - 只處理自己負責的道、狀態為 NG 的物品
    - 誰先到先吸；預計到達相差 tie_window_s 以內算同時到，先吸內側 (priority 小)
    - 手臂空下來時已經來不及的物品，標記為未攔截 (missed)，讓它繼續往下走
    """

    def __init__(self, arm, lanes, lead_s, lateral_s, tie_window_s, late_tolerance_s):
        self.arm = arm
        self.lanes = {lane.id: lane for lane in lanes if lane.arm == arm}
        if not self.lanes:
            raise ValueError(f"{arm} 手臂沒有分配到任何一道")
        self.lead_s = lead_s
        self.lateral_s = lateral_s
        self.tie_window_s = tie_window_s
        self.late_tolerance_s = late_tolerance_s
        self.home_lane = min(self.lanes.values(), key=lambda lane: lane.priority).id
        self.current_lane = self.home_lane

    def _ready_time(self, now, lane_id):
        return now + (self.lateral_s if lane_id != self.current_lane else 0.0)

    def next_job(self, items, now, cycle_s=None, return_home=True, prepare_s=None, alignment_s=None):
        """手臂空閒時呼叫。回傳 (Job 或 None, 本次判定為未攔截的物品清單)。"""
        missed = []
        candidates = [i for i in items
                      if i.state == "pending" and i.status == "NG"
                      and i.lane in self.lanes and i.t_arrive is not None]
        alignment = {i.event_id: alignment_s(i) if alignment_s else 0.0 for i in candidates}
        for item in candidates:
            fire_at = item.t_arrive - self.lead_s
            ready = self._ready_time(now, item.lane) + alignment[item.event_id]
            if fire_at + self.late_tolerance_s < ready:
                item.state, item.reason = "missed", "too_late"
                missed.append(item)
        candidates = [i for i in candidates if i.state == "pending"]
        if not candidates:
            return None, missed
        first = min(i.t_arrive for i in candidates)
        def priority(item):
            if item.t_arrive <= first + self.tie_window_s:
                return (0, self.lanes[item.lane].priority, item.t_arrive)
            return (1, 0, item.t_arrive)

        ordered = sorted(candidates, key=priority)
        chosen = ordered[0]
        if cycle_s is not None:
            for item in ordered:
                start = max(item.t_arrive - self.lead_s,
                            self._ready_time(now, item.lane) + alignment[item.event_id])
                ready = start + cycle_s(item)
                return_lane = self.home_lane if return_home else item.lane
                if any(other is not item and ready + alignment[other.event_id]
                       + (self.lateral_s if other.lane != return_lane else 0.0)
                       <= other.t_arrive - self.lead_s for other in ordered):
                    chosen = item
                    break
        fire_at = chosen.t_arrive - self.lead_s
        ready = self._ready_time(now, chosen.lane) + alignment[chosen.event_id]
        if prepare_s is not None and fire_at > ready + prepare_s:
            return None, missed
        chosen.state = "assigned"
        return Job(chosen, chosen.lane, fire_at), missed


# ============================ 手臂點位 ============================

def resolve_arm_points(acfg, lane_ids, products):
    """把 config 的「皮帶面 Z + 離皮帶高度」換成手臂絕對座標。

    皮帶面 Z 可以每道各自量（lanes.Lx.belt_z），沒填就用手臂共用的 belt_z。
    等待、吸取高度依每道的皮帶面；安全、放開高度用最高的那道，比較保守。
    回傳 (points, missing)。missing 是還沒填、會擋住空跑/實吸的項目；
    收集盒缺少只影響該物品（記成 box_not_set），不放進 missing。
    """
    missing = []
    h = acfg.get("heights_above_belt_mm") or {}
    for key in ("hover", "safe", "release"):
        if h.get(key) is None:
            missing.append(f"heights_above_belt_mm.{key}")
    pick = h.get("pick") or {}
    for product in products:
        if pick.get(product) is None:
            missing.append(f"heights_above_belt_mm.pick.{product}")
    raw_lanes = {}
    for lane in lane_ids:
        p = (acfg.get("lanes") or {}).get(lane) or {}
        if p.get("x") is None or p.get("y") is None:
            missing.append(f"lanes.{lane}")
        belt_z = p.get("belt_z", acfg.get("belt_z"))
        if belt_z is None:
            missing.append(f"lanes.{lane}.belt_z")
        raw_lanes[lane] = (p, belt_z)
    boxes = {name: {"x": float(b["x"]), "y": float(b["y"])}
             for name, b in (acfg.get("ng_boxes") or {}).items()
             if b and b.get("x") is not None and b.get("y") is not None}
    if missing:
        return None, missing
    if any(float(pick[p]) < 0 for p in products):
        raise ValueError("吸取高度不能低於皮帶面")
    lanes = {}
    for lane, (p, belt_z) in raw_lanes.items():
        z0 = float(belt_z)
        lanes[lane] = {"x": float(p["x"]), "y": float(p["y"]), "belt_z": z0,
                       "hover_z": z0 + float(h["hover"]),
                       "pick_z": {product: z0 + float(pick[product]) for product in products},
                       "world_y": None if p.get("world_y") is None else float(p["world_y"])}
        if not all(z < lanes[lane]["hover_z"] for z in lanes[lane]["pick_z"].values()):
            raise ValueError("吸取高度必須低於等待高度")
    top = max(v["belt_z"] for v in lanes.values()) if lanes else 0.0
    points = {"safe_z": top + float(h["safe"]), "release_z": top + float(h["release"]),
              "products": list(products), "lanes": lanes, "boxes": boxes,
              "align": acfg.get("align_to_item") is True and acfg.get("world_y_slope") is not None,
              "world_y_slope": acfg.get("world_y_slope"),
              "min_reach_radius_mm": float(acfg.get("min_reach_radius_mm", 137))}
    if any(v["hover_z"] > points["safe_z"] for v in lanes.values()) or points["release_z"] > points["safe_z"]:
        raise ValueError("等待高度、放開高度都不能高於安全高度")
    return points, []
