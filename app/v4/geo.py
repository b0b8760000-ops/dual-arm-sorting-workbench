"""幾何：工作站尺寸、鏡頭投影、手臂骨架、範圍檢查、量測的算式。

和前端 web/src 的 scene/layout.js、scene/lens.js、arm/kinematics.js、arm/rules.js、flow/measure.js、flow/targets.js
是同一套數字與規則。後端不信任前端算的結果，寫入前一律用這裡重算。測試會拿兩邊比對。
單位 mm、度；人量的 Y、原本那組、寫給 08 的設定，Y＝0 都在右側鐵邊內側；這裡面算的 Y 一律多 RAIL。
"""

import math

import numpy as np

RAIL = 50.0  # 裡面算的 Y 比鐵邊內側多多少；固定的，不跟著量到的鐵邊變
GREEN = 62.0  # 綠帶從哪裡開始（裡面算的 Y）：離鐵邊內側約 12
ARMS = ("right", "left")
CAMERAS = ("main", "left", "right")
PRODUCTS = ("tape", "eraser")
CLASS_OF = {"tape": "correction-tape", "eraser": "eraser"}
PRODUCT_OF = {value: key for key, value in CLASS_OF.items()}

BASE = {"right": {"x": 920.0, "y": -69.0, "yaw": 90.0, "pickX": 840.0}, "left": {"x": 920.0, "y": 469.0, "yaw": -90.0, "pickX": 993.0}}
LANES = {"L4": ("right", 50.0, 117.5), "L3": ("right", 117.5, 175.5), "L2": ("left", 237.5, 295.0), "L1": ("left", 295.0, 350.0)}
LANE_ARM = {lane: row[0] for lane, row in LANES.items()}
INNER = {"right": "L3", "left": "L2"}
BINS = {("right", "tape"): (740.0, -89.0), ("right", "eraser"): (1100.0, -89.0), ("left", "tape"): (740.0, 489.0), ("left", "eraser"): (1100.0, 489.0)}
LENS = {
    "main": {"at": (266, 200, 370), "look": (266, 200, 0), "up": (-1, 0, 0), "fov": 32.13},
    "left": {"at": (380, 366, 274), "look": (950, 212, 0), "up": (0, 0, 1), "fov": 55},
    "right": {"at": (393, 61, 262), "look": (780, 171, 0), "up": (0, 0, 1), "fov": 55},
}
FRAME = (1280, 720)  # 鏡頭送出來的原始畫面
# 左右鏡頭是直著鎖的，原始畫面會橫躺。這裡的角度：原始畫面要順時針轉幾度才是正的。
# 網頁、標點、找物品一律用轉正後的畫面；只有寫給 08 的鏡頭換算檔用原始畫面。
MOUNT = {"main": 0, "left": 90, "right": 270}
TURNS = (0, 90, 180, 270)
CROSSES = {
    "main": {"1": (215, 85), "2": (215, 200), "3": (215, 335), "4": (315, 335), "5": (315, 200), "6": (315, 85), "A": (265, 130), "B": (265, 270)},
    "left": {"1": (760, 140), "2": (760, 270), "3": (960, 95), "4": (960, 195), "5": (1150, 95), "6": (1150, 270), "A": (860, 170), "B": (1060, 140)},
    "right": {"1": (760, 270), "2": (760, 130), "3": (960, 305), "4": (960, 205), "5": (1150, 305), "6": (1150, 130), "A": (860, 230), "B": (1060, 260)},
}
CHECK_IDS = ("A", "B")


def crosses(camera, near=GREEN):
    """十字貼哪裡。綠帶的位置和預設不一樣時，跟著一起移（取整數，才好貼）。"""
    off = math.floor(near - GREEN + 0.5)
    return {key: (x, y + off) for key, (x, y) in CROSSES[camera].items()}


# ---- 鏡頭 ----
_unit = lambda a: np.asarray(a, float) / np.linalg.norm(a)


def frame_size(turn):
    """轉正後的畫面大小。"""
    return FRAME if turn % 180 == 0 else (FRAME[1], FRAME[0])


def turn_matrix(turn):
    """原始畫面的點 → 轉正後的點（3×3）。"""
    w, h = FRAME[0] - 1, FRAME[1] - 1
    return np.array({0: [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 90: [[0, -1, h], [1, 0, 0], [0, 0, 1]], 180: [[-1, 0, w], [0, -1, h], [0, 0, 1]], 270: [[0, 1, 0], [-1, 0, w], [0, 0, 1]]}[turn], float)


def retwist(pixel, old, new):
    """轉 old 度時看到的點，在轉 new 度的畫面上是哪一點。"""
    u, v, _ = turn_matrix(new) @ np.linalg.inv(turn_matrix(old)) @ [pixel[0], pixel[1], 1.0]
    return float(u), float(v)


def project(camera, x, y, z=0.0):
    """工作站的一點在「轉正後」的畫面上是哪裡。"""
    lens = LENS[camera]
    at = np.asarray(lens["at"], float)
    forward = _unit(np.asarray(lens["look"], float) - at)
    right = _unit(np.cross(forward, lens["up"]))
    top = np.cross(right, forward)
    gap = np.asarray((x, y, z), float) - at
    depth = gap @ forward
    if depth <= 1:
        return None
    width, height = frame_size(MOUNT[camera])
    focal = height / 2 / math.tan(math.radians(lens["fov"]) / 2)
    return width / 2 + focal * (gap @ right) / depth, height / 2 - focal * (gap @ top) / depth


# ---- 手臂骨架（官方 URDF，含 50 mm 吸盤）----
JOINTS = [
    ((0, 0, 0.127), (0, 0, 0), 1, -1.919, 2.792),
    ((0.029687, 0, 0), (-1.5708, -1.5708, 0), 1, -0.61, 1.221),
    ((0.108, 0, 0), (0, 0, 0), 1, -2.094, 1.047),
    ((0.02, 0.16875, 0), (-1.5708, 0, 0), 1, -3.141, 2.53),
    ((0, 0, 0), (1.5708, -1.5708, 0), 1, -3.49, 0.523),
    ((0, 0, 0), (-1.5708, 0, 0), -1, -6.283, 6.283),
]
CUP = 0.05  # 3D 與模擬手臂的吸盤長
CONTROLLER = 0.02428  # 真的控制器報 X、Y、Z 時當成的長度（和回原點實錄比對，差 0.23 mm 內）
TOOL = CUP  # 現在用哪一個；開真設備時由 Service 換掉


def _euler(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr], [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr], [-sp, cp * sr, cp * cr]])


_FIXED = [_euler(*row[1]) for row in JOINTS]


def forward(angles):
    """六軸（弧度）→ 吸盤口位置 p（m）、朝向 R、每一軸的位置與方向。"""
    p, R, axes = np.zeros(3), np.eye(3), []
    for (xyz, _rpy, sign, _lo, _hi), fixed, angle in zip(JOINTS, _FIXED, angles):
        p = p + R @ np.asarray(xyz, float)
        R = R @ fixed
        axes.append((p, R @ np.array([0, 0, sign], float)))
        c, s = math.cos(angle * sign), math.sin(angle * sign)
        R = R @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    return p + R @ np.array([0, 0, TOOL]), R, axes


def tip_of(pose):
    x, y, z = forward([math.radians(v) for v in pose])[0] * 1000
    return {"x": round(float(x), 3), "y": round(float(y), 3), "z": round(float(z), 3)}


def solve_down(x, y, z):
    """吸盤朝下、吸盤口到 (x, y, z) mm 的六軸角度（度）；超出就停在限制上。"""
    r, height = math.hypot(x, y) / 1000, z / 1000
    upper_len, fore_len = 0.108, math.hypot(0.16875, 0.02)
    dx, dz = r - 0.029687, height + TOOL - 0.127
    far = min(fore_len + upper_len - 1e-4, max(abs(fore_len - upper_len) + 1e-4, math.hypot(dx, dz)))
    line = math.atan2(dz, dx)
    inner = math.acos(min(1, max(-1, (upper_len**2 + far**2 - fore_len**2) / (2 * upper_len * far))))
    upper = line + inner
    fore = math.atan2(math.sin(line) * far - upper_len * math.sin(upper), math.cos(line) * far - upper_len * math.cos(upper))
    j2 = math.pi / 2 - upper
    j3 = math.atan2(0.02, 0.16875) - fore - j2
    angles = [math.atan2(y, x), j2, j3, 0, -(j2 + j3), 0]
    return [math.degrees(min(row[4], max(row[3], value))) for row, value in zip(JOINTS, angles)]


def move_tip(pose, x, y, z):
    """朝向不變，吸盤口移到 (x, y, z) mm；搆不到回傳 None。"""
    q = np.array([math.radians(v) for v in pose])
    p0, R0, _ = forward(q)
    goal = np.array([x, y, z], float) / 1000
    if R0[2, 2] < -0.99999:  # 吸盤垂直向下：直接算，J6 補回轉掉的角度
        down = solve_down(x, y, z)
        if math.dist(tuple(tip_of(down).values()), (x, y, z)) > 0.05:
            return None
        now = forward([math.radians(v) for v in down])[1]
        turn = math.atan2(R0[1, 0], R0[0, 0]) - math.atan2(now[1, 0], now[0, 0])
        for sign in (1, -1):
            trial = list(down)
            trial[5] = math.degrees((sign * turn + math.pi) % (2 * math.pi) - math.pi)
            if np.abs(forward([math.radians(v) for v in trial])[1] - R0).max() < 1e-3:
                return trial
        return None
    parts = max(1, math.ceil(float(np.linalg.norm(goal - p0)) / 0.03))
    for i in range(1, parts + 1):
        q = _reach(p0 + (goal - p0) * i / parts, R0, q)
        if q is None:
            return None
    return [math.degrees(v) for v in q]


def _reach(p, R, seed):
    weight, q = 5.0, np.array(seed, float)
    for _ in range(80):
        at, now, axes = forward(q)
        dp = p - at
        dw = sum(np.cross(now[:, c], R[:, c]) for c in range(3)) / 2
        if np.linalg.norm(dp) < 2e-6 and np.linalg.norm(dw) < 1e-5:
            return q
        J = np.array([np.concatenate([np.cross(axis, at - where) * weight, axis]) for where, axis in axes])
        e = np.concatenate([dp * weight, dw])
        step = np.linalg.solve(J @ J.T + 1e-6 * np.eye(6), J @ e)
        q = q + step * min(1.0, 0.35 / float(np.abs(step).max()))
    return None


# ---- 範圍 ----
_JOINT_LIMITS = [(-110, 160), (-35, 70), (-120, 60), (-180, 145), (-200, 30), (-360, 360)]
LIMITS = {"right": {"x": (80, 280), "y": (-190, 180), "z": (30, 260)}, "left": {"x": (80, 280), "y": (-190, 180), "z": (20, 260)}}
SIM_ZONES = {"belt": {"x": (80, 280), "y": (-190, 180), "z": (-6, 260)}, "bin": {"x": (-120, 280), "y": (-260, 260), "z": (60, 260)}}
MIN_REACH = 137.0
SPEED = (1, 50)  # mm/秒、°/秒。50＝3000 mm/分，手動與自動走位的上限
STEP = (0.1, 20)


class Refused(Exception):
    """不合規定，手臂完全沒動。帶著給畫面看的原因。"""

    def __init__(self, code, **extra):
        super().__init__(code)
        self.code, self.extra = code, extra


def number(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Refused("not-number", name=name)
    return float(value)


def inside(name, value, limits, unit):
    value = number(name, value)
    for side, limit, wrong in (("min", limits[0], value < limits[0] - 1e-6), ("max", limits[1], value > limits[1] + 1e-6)):
        if wrong:
            raise Refused("out-of-range", name=name, side=side, limit=limit, unit=unit)
    return value


def check_box(xyz, box):
    for axis in ("x", "y", "z"):
        inside(axis.upper(), xyz[axis], box[axis], "mm")


def check_pose(pose):
    if not isinstance(pose, (list, tuple)) or len(pose) != 6:
        raise Refused("not-number", name="J1")
    for index, (value, limits) in enumerate(zip(pose, _JOINT_LIMITS)):
        inside(f"J{index + 1}", value, limits, "°")


def reachable(pose):
    return pose is not None and all(lo - 1e-6 <= value <= hi + 1e-6 for value, (lo, hi) in zip(pose, _JOINT_LIMITS))


# ---- 世界 ↔ 手臂（工作站圖面上的位置；只給模擬與第一次的大概位置用）----
def drawn_affine(arm, origin="rail"):
    """[[a11, a12, tx], [a21, a22, ty]]"""
    base, yaw = BASE[arm], math.radians(BASE[arm]["yaw"])
    c, s = round(math.cos(yaw), 12), round(math.sin(yaw), 12)
    y0 = base["y"] - (RAIL if origin == "belt" else 0)
    return [[c, s, -base["x"] * c - y0 * s], [-s, c, base["x"] * s - y0 * c]]


def apply_affine(matrix, point):
    return [row[0] * point[0] + row[1] * point[1] + row[2] for row in matrix]


# ---- 量測（和 flow/measure.js 一樣的標準）----
CAMERA_LIMIT = {"main": 1.0, "left": 3.0, "right": 3.0}
ARM_FIT, ARM_CHECK, HEIGHT_GAP, LANE_MIN = 2.0, 3.0, 4.0, 40.0


def fit_homography(points):
    """畫面 → 皮帶 mm；至少 4 點，解不出來回傳 None。"""
    if len(points) < 4:
        return None
    pixel, world = (np.array([p[key] for p in points], float) for key in ("pixel", "world"))

    def normal(values):
        mean = values.mean(axis=0)
        size = float(np.linalg.norm(values - mean, axis=1).mean()) or 1.0
        return mean, size

    (pm, ps), (wm, ws) = normal(pixel), normal(world)
    rows, values = [], []
    for (u, v), (x, y) in zip((pixel - pm) / ps, (world - wm) / ws):
        rows += [[u, v, 1, 0, 0, 0, -x * u, -x * v], [0, 0, 0, u, v, 1, -y * u, -y * v]]
        values += [x, y]
    A = np.array(rows)
    if np.linalg.matrix_rank(A, tol=1e-6) < 8:
        return None
    h = np.linalg.lstsq(A, np.array(values), rcond=None)[0]
    if not np.isfinite(h).all() or np.abs(h).max() > 1e8:
        return None
    model = {"h": h.tolist(), "from": {"mean": pm.tolist(), "size": ps}, "to": {"mean": wm.tolist(), "size": ws}}
    return model


def matrix_of(model):
    """前端格式的鏡頭模型 → 一般的 3×3 矩陣（08 的程式讀這個）。"""
    h = model["h"]
    size, mean = model["from"]["size"], model["from"]["mean"]
    to_size, to_mean = model["to"]["size"], model["to"]["mean"]
    N = np.array([[1 / size, 0, -mean[0] / size], [0, 1 / size, -mean[1] / size], [0, 0, 1]])
    H = np.array([h[0:3], h[3:6], [h[6], h[7], 1]])
    back = np.array([[to_size, 0, to_mean[0]], [0, to_size, to_mean[1]], [0, 0, 1]])
    M = back @ H @ N
    return (M / M[2, 2]).tolist()


def to_world(matrix, pixel):
    x, y, w = np.asarray(matrix, float) @ np.array([pixel[0], pixel[1], 1.0])
    return [float(x / w), float(y / w)]


def _gap(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def judge_camera(camera, points, checks):
    limit = CAMERA_LIMIT[camera]
    errors = lambda model, rows: [{"id": p["id"], "error": _gap(to_world(matrix_of(model), p["pixel"]), p["world"])} for p in rows]
    model = fit_homography(points)
    if model is None or not checks:
        return {"pass": False, "limit": limit, "model": None, "points": [], "checks": [], "blame": None}
    rows, tests = errors(model, points), errors(model, checks)
    worst = max(tests, key=lambda one: one["error"])
    ok, blame = worst["error"] <= limit, None
    if not ok:
        blame, least = {"kind": "check", **worst}, limit
        for one in points:
            without = fit_homography([p for p in points if p is not one])
            left = max(e["error"] for e in errors(without, checks)) if without else None
            if left is not None and left <= least:
                least, blame = left, {"kind": "point", **errors(without, [one])[0]}
                rows = errors(without, points)
    return {"pass": ok, "limit": limit, "model": model, "points": rows, "checks": tests, "blame": blame}


def fit_affine(points):
    """皮帶 mm → 手臂座標；至少 3 點、不能排成一線。"""
    if len(points) < 3:
        return None
    world = np.array([p["world"] for p in points], float)
    arm = np.array([p["arm"] for p in points], float)
    mean = world.mean(axis=0)
    size = float(np.linalg.norm(world - mean, axis=1).mean()) or 1.0
    A = np.column_stack([(world - mean) / size, np.ones(len(points))])
    if np.linalg.svd(A, compute_uv=False)[-1] < 1e-3:
        return None
    k = np.linalg.lstsq(A, arm, rcond=None)[0].T
    return [[k[i][0] / size, k[i][1] / size, k[i][2] - (k[i][0] * mean[0] + k[i][1] * mean[1]) / size] for i in (0, 1)]


def invert_affine(matrix, point):
    """apply_affine 反過來：手臂座標 → 皮帶 mm。"""
    (a, b, tx), (c, d, ty) = matrix
    det, x, y = a * d - b * c, point[0] - tx, point[1] - ty
    return [(d * x - b * y) / det, (a * y - c * x) / det]


def model_of_affine(matrix):
    """一般矩陣 → 前端 worldToArm 用的格式。"""
    (a, b, tx), (c, d, ty) = [[float(v) for v in row] for row in matrix]
    return {"x": [a, b, tx], "y": [c, d, ty], "from": {"mean": [0, 0], "size": 1}}


def judge_arm(points):
    errors = lambda matrix, rows: [{"id": p["id"], "error": _gap(apply_affine(matrix, p["world"]), p["arm"])} for p in rows]
    matrix = fit_affine(points)
    if matrix is None:
        return {"pass": False, "limit": ARM_FIT, "model": None, "points": [], "blame": None}
    rows = errors(matrix, points)
    ok, blame, least = max(e["error"] for e in rows) <= ARM_FIT, None, math.inf
    if not ok:
        for one in points:
            rest = [p for p in points if p is not one]
            without = fit_affine(rest)
            if without is None:
                continue
            left = max(e["error"] for e in errors(without, rest))
            if left < least:
                least, blame, rows = left, {"kind": "point", **errors(without, [one])[0]}, errors(without, points)
    return {"pass": ok, "limit": ARM_FIT, "model": model_of_affine(matrix), "points": rows, "blame": blame}
