"""模擬現場：兩支手臂的控制器、輸送帶與上面的東西、三台鏡頭看到的畫面。不碰任何真設備。

手臂模擬到「序列埠」這一層：SimSerial 收到的字和真控制器一樣，回的字也一樣，
所以上面的手臂程式（arms.py）在模擬與真設備走同一條路。
現場的位置照網頁 3D 的尺寸；畫面不知道這些數字，一樣要用量的。
"""

import collections
import json
import math
import os
import random
import re
import threading
import time

import numpy as np

import geo

PORT_OF = {"right": "COM3", "left": "COM5"}
BELT = 24.9  # 真的帶速 mm/s
CONTACT = {"L4": -0.5, "L3": 1.5, "L2": 0.5, "L1": 0.0}  # 吸盤剛好碰到皮帶時的手臂 Z
HALF = {"tape": 56.0, "eraser": 22.5}
LAG = {"right": 0.12, "left": 0.28}  # 收到指令到真的開始動
HOME_S = 2.4
ENTER_X = 166.0
PATTERN = [("eraser", True, "L3"), ("tape", False, "L2"), ("tape", True, "L2"), ("eraser", False, "L4"), ("tape", True, "L4"), ("eraser", False, "L3"), ("eraser", True, "L1"), ("tape", False, "L1")]
EVERY = 7.0


def wobble(seed):
    h = 7
    for c in str(seed):
        h = (h * 31 + ord(c)) % 9973
    return ((h % 201) - 100) / 100


class SimController:
    """一支手臂的控制器。斷線不會讓它跑掉；重新接上會鎖住，要先回原點。"""

    def __init__(self, arm):
        self.arm = arm
        self.lock = threading.RLock()
        self.pose = geo.solve_down(150.0, 0.0, 170.0)
        self.queue = collections.deque()  # (目標六軸, 秒)
        self.now = None  # (從, 到, 開始, 秒)
        self.mode = "Alarm"
        self.pump, self.valve, self.absolute = 0, 0, True
        self.plugged, self.dead = True, False
        self.bias = float(os.environ.get("V4_SIM_BIAS", 0))  # 走直線固定差幾 mm：真的手臂停下來不會剛好在那一點
        self.fault = None  # "home"、"move"、"alarm"：下一次動作出事
        self.late = 0.0  # 每個動作多慢幾秒
        self.log = collections.deque(maxlen=400)

    # ---- 時間 ----
    def tick(self):
        t = time.monotonic()
        while True:
            if self.now is None:
                if not self.queue:
                    return
                goal, seconds, start = self.queue.popleft()
                self.now = (list(self.pose), goal, max(start, t if start is None else start), seconds)
            begin, goal, start, seconds = self.now
            done = 1.0 if seconds <= 0 else (t - start) / seconds
            if done < 1:
                part = max(0.0, done)
                self.pose = [a + (b - a) * part for a, b in zip(begin, goal)]
                if self.fault == "alarm" and part > 0.5:
                    self.fault, self.queue, self.now, self.mode = None, collections.deque(), None, "Alarm"
                return
            self.pose, self.now = list(goal), None
            if self.mode == "Home":
                self.mode = "Idle"
            if self.queue:
                goal, wait, _ = self.queue.popleft()
                self.queue.appendleft((goal, wait, start + seconds))

    def last(self):
        return self.queue[-1][0] if self.queue else self.now[1] if self.now else self.pose

    def push(self, goal, seconds):
        lag = LAG[self.arm] + self.late if not self.queue and self.now is None else 0
        self.queue.append((list(goal), seconds, time.monotonic() + lag))

    # ---- 指令 ----
    def command(self, line):
        """回傳要回的字。"""
        if line != "?":  # 問狀態太多，會把真正的指令擠掉
            self.log.append(line)
        self.tick()
        if line == "?":
            return self.status()
        if line in ("%", ""):
            return ""
        if line == "$X":
            self.mode = "Idle" if self.mode == "Alarm" else self.mode
            return "ok"
        if line == "$H":
            if self.fault == "home":
                self.fault, self.mode = None, "Alarm"
                self.pose = [v / 2 for v in self.pose]
                return "ALARM:8"
            self.queue.clear()
            self.now, self.mode = None, "Home"
            self.push([0.0] * 6, HOME_S)
            return "ok"
        if self.mode == "Alarm":
            return "error:9"
        found = re.fullmatch(r"M3S(\d+)", line)
        if found:
            self.pump = int(found[1])
            return "ok"
        found = re.fullmatch(r"M4E(\d+)", line)
        if found:
            self.valve = int(found[1])
            return "ok"
        words = line.split()
        if all(word in ("M20", "M21", "G90", "G91") for word in words):
            return "ok"
        return self.motion(words)

    def motion(self, words):
        values = {word[0]: float(word[1:]) for word in words if word[0] in "XYZABCF"}
        feed = max(1.0, values.get("F", 1200.0)) / 60
        start = self.last()
        if self.fault == "move":  # 卡住：接了指令，走到一半就不動，也不回報到了
            self.fault, self.dead = None, True
            values = {}
            self.push([a * 0.98 for a in start], 1.0)
            self.mode = "Run"
            return "ok"
        if "M21" in words:
            keys = "XYZABC"
            goal = [values.get(key, now if "G90" in words else 0) + (now if "G91" in words else 0) for key, now in zip(keys, start)]
            travel = max(abs(b - a) for a, b in zip(start, goal))
        else:
            at = geo.tip_of(start)
            want = [values.get(axis, at[axis.lower()] if "G90" in words else 0) + (at[axis.lower()] if "G91" in words else 0) for axis in "XYZ"]
            goal = geo.move_tip(start, want[0] + self.bias, *want[1:])
            travel = math.dist(want, tuple(at.values()))
        if not geo.reachable(goal):
            self.mode = "Alarm"
            return "ALARM:2"
        self.push(goal, travel / feed)
        return "ok"

    def status(self):
        moving = self.now is not None or bool(self.queue)
        mode = self.mode if self.mode in ("Alarm", "Home") else "Run" if moving or self.dead else "Idle"
        j, at = self.pose, geo.tip_of(self.pose)
        angles = ",".join(f"{v:.3f}" for v in (j[3], j[4], j[5], 0, j[0], j[1], j[2]))
        spin = 0.0 if abs(j[0] + j[5]) < 0.6 or abs(j[0] - j[5]) < 0.6 else j[5]
        return (f"<{mode},Angle(ABCDXYZ):{angles},Cartesian coordinate(XYZ RxRyRz):{at['x']:.3f},{at['y']:.3f},{at['z']:.3f},{spin:.3f},0.000,0.000,"
                f"Pump PWM:{self.pump},Valve PWM:{self.valve},Motion_MODE:0>")

    def reset(self):
        self.tick()
        self.queue.clear()
        self.now, self.mode, self.dead, self.pump = None, "Alarm", False, 0


class SimSerial:
    """長得像 serial.Serial。"""

    def __init__(self, world, port=None, **_):
        self.world, self.port, self.is_open = world, port, False
        self.baudrate, self.stopbits, self.timeout = 115200, 1, 0.1
        self._out, self._in = bytearray(), bytearray()
        self.arm = None

    def open(self):
        arm = next((one for one, name in PORT_OF.items() if name == self.port), None)
        if arm is None or not self.world.arms[arm].plugged:
            raise OSError(f"模擬：找不到 {self.port}")
        self.arm = self.world.arms[arm]
        with self.arm.lock:
            self.arm.reset()  # 真的控制器接上序列埠就會重新啟動
        self.is_open = True

    def _alive(self):
        if not self.is_open or not self.arm.plugged:
            raise OSError("模擬：序列埠斷了")

    def write(self, data):
        self._alive()
        self._in += data
        while b"\n" in self._in:
            line, _, rest = bytes(self._in).partition(b"\n")
            self._in = bytearray(rest)
            with self.arm.lock:
                answer = self.arm.command(line.decode("utf-8", "ignore").strip())
            if answer:
                self._out += answer.encode() + b"\r\n"
        return len(data)

    def readline(self):
        deadline = time.monotonic() + (self.timeout or 0)
        while True:
            self._alive()
            if b"\n" in self._out:
                line, _, rest = bytes(self._out).partition(b"\n")
                self._out = bytearray(rest)
                return line + b"\n"
            if time.monotonic() >= deadline:
                return b""
            time.sleep(0.004)

    def read(self, size=1):
        self._alive()
        got, self._out = bytes(self._out[:size]), self._out[size:]
        return got

    @property
    def in_waiting(self):
        self._alive()
        return len(self._out)

    def reset_input_buffer(self):
        self._out.clear()

    def close(self):
        self.is_open = False


class World:
    """皮帶上有什麼、紙貼在哪。camera_file：給另一個程序（辨識）看的現況。"""

    def __init__(self, camera_file=None):
        self.lock = threading.RLock()
        self.arms = {arm: SimController(arm) for arm in geo.ARMS}
        self.writing = threading.Lock()
        self.camera_file = camera_file
        self.belt = []  # {id, product, bad, y, born, v, blur}
        self.still = None  # 停帶時放的那一件
        self.crosses = {}  # camera → {id: (x, y)}
        self.missing_cameras = set()
        self.auto = None  # 一直放料：從幾時開始、放到第幾件
        self.quirks = []  # 接下來要發生的狀況
        self.misread_turn = {}  # 第幾件：單數偏高、雙數偏低
        self.sense = None  # 鏡頭測速不準："jitter" 忽高忽低 ±15%、"bias" 固定偏高 10%。皮帶真的速度不變
        self.count = 0

    # ---- 輸送帶 ----
    def place(self, product, bad, lane, wait=0.0):
        """有人在鏡頭前面放一件。"""
        with self.lock:
            self.count += 1
            quirk = next((one for one in self.quirks if one in ("blur", "wrong") or bad), None)
            if quirk:
                self.quirks.remove(quirk)
            _, y0, y1 = geo.LANES[lane]
            item = {"id": self.count, "product": product, "bad": bool(bad), "y": (y0 + y1) / 2 + 3 * wobble(f"y{self.count}"), "born": time.time() + 0.2 + float(wait),
                    "v": BELT, "blur": quirk == "blur", "slip": quirk == "slip", "look": bool(bad) != (quirk == "wrong"), "lane": lane}
            self.belt.append(item)
            self.flush()
            return item

    def misread(self, message):
        """鏡頭送來的測速加上誤差；位置與時間不動。忽高忽低：一件偏高、下一件偏低，每一格又不一樣。"""
        if not self.sense:
            return message
        if self.sense == "bias":
            off = 1.10
        else:
            turn = self.misread_turn.setdefault(message.get("event_id"), len(self.misread_turn))
            off = 1 + (-1 if turn % 2 else 1) * random.uniform(0.07, 0.15)
        return {**message, **{key: message[key] * off for key in ("speed_mm_s", "speed_full_mm_s") if message.get(key)}}

    @staticmethod
    def x_of(item, t):
        return ENTER_X - HALF[item["product"]] - 4 + item["v"] * (t - item["born"])

    def seconds_in_view(self, product):
        return (geo.FRAME[1] / 3.38 + 2 * HALF[product]) / BELT

    def clear_belt(self):
        with self.lock:
            self.belt, self.auto = [], None
            self.flush()

    def start_auto(self):
        self.auto = {"at": time.time() + 0.5, "k": 0}

    def tick(self):
        """定時呼叫：自動放料、把離開很久的收掉。"""
        with self.lock:
            now = time.time()
            if self.auto and now >= self.auto["at"] + self.auto["k"] * EVERY:
                self.place(*PATTERN[self.auto["k"] % len(PATTERN)])
                self.auto["k"] += 1
            kept = [one for one in self.belt if self.x_of(one, now) < 1300]
            if len(kept) != len(self.belt):
                self.belt = kept
                self.flush()

    def flush(self):
        if not self.camera_file:
            return
        temp = f"{self.camera_file}.tmp"
        with self.writing:
            with open(temp, "w", encoding="utf-8") as file:
                json.dump({"belt": self.belt, "missing": sorted(self.missing_cameras)}, file)
            until = time.time() + 5
            while True:
                try:
                    return os.replace(temp, self.camera_file)
                except PermissionError:  # 另一邊剛好在讀；一定要寫進去，不然畫面會少一件
                    if time.time() > until:
                        raise
                    time.sleep(0.003)

    # ---- 吸盤 ----
    def held_by(self, arm):
        """第 5 關：吸盤是不是真的吸到停著的那一件。"""
        item, controller = self.still, self.arms[arm]
        if not item or controller.pump < 900:
            return False
        at = geo.tip_of(controller.pose)
        want = geo.apply_affine(geo.drawn_affine(arm), (item["x"], item["y"]))
        return math.hypot(at["x"] - want[0], at["y"] - want[1]) < 12 and at["z"] < 20

    def feel(self, arm, lane, z):
        gap = z - CONTACT[lane]
        return "loose" if gap > 0.55 else "snug" if gap > -0.55 else "tight"


# ---- 鏡頭畫面 ----
SPRITE = 4.0  # 圖片每 mm 幾個像素


class Painter:
    """照鏡頭的位置把皮帶、十字紙、物品畫成 1280×720 的原始影像；左右鏡頭直著鎖，所以送出來是橫躺的。
    物品是現場截圖裁下來的。"""

    def __init__(self, assets):
        import cv2

        self.cv2, self.sprites, self.back = cv2, {}, {}
        for product in geo.PRODUCTS:
            for bad in (False, True):
                path = os.path.join(assets, f"{product}_{'bad' if bad else 'good'}.png")
                self.sprites[product, bad] = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED)
        rng = np.random.default_rng(4)
        self.noise = rng.normal(0, 3, (geo.FRAME[1], geo.FRAME[0], 1)).astype(np.int16)
        self.back_out = {0: None, 90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}  # 正的 → 鏡頭實際送出來的

    def warp(self, frame, camera, picture, mask, corners):
        """corners：圖片左上、右上、右下、左下在工作站的 (x, y)。"""
        cv2 = self.cv2
        spots = [geo.project(camera, x, y) for x, y in corners]
        if any(spot is None for spot in spots):
            return
        spots = np.array(spots, np.float32)
        low = np.floor(spots.min(axis=0)).astype(int) - 1
        high = np.ceil(spots.max(axis=0)).astype(int) + 2
        x0, y0 = max(0, low[0]), max(0, low[1])
        x1, y1 = min(frame.shape[1], high[0]), min(frame.shape[0], high[1])
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        h, w = picture.shape[:2]
        # 圖片的邊緣在第 0 個像素的左緣，所以是 -0.5
        source = np.array([[-0.5, -0.5], [w - 0.5, -0.5], [w - 0.5, h - 0.5], [-0.5, h - 0.5]], np.float32)
        M = cv2.getPerspectiveTransform(source, spots - np.array([x0, y0], np.float32))
        size = (int(x1 - x0), int(y1 - y0))
        art = cv2.warpPerspective(picture, M, size, flags=cv2.INTER_AREA if camera != "main" else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        alpha = cv2.warpPerspective(mask, M, size, flags=cv2.INTER_LINEAR).astype(np.float32)[..., None] / 255
        part = frame[y0:y1, x0:x1]
        part[:] = (part * (1 - alpha) + art * alpha).astype(np.uint8)

    def background(self, camera):
        if camera not in self.back:
            cv2 = self.cv2
            width, height = geo.frame_size(geo.MOUNT[camera])
            frame = np.full((height, width, 3), (70, 74, 78), np.uint8)
            for color, (x0, x1, y0, y1) in (((225, 228, 228), (-100, 1600, 0, 50)), ((96, 128, 42), (-100, 1600, 50, 350)), ((225, 228, 228), (-100, 1600, 350, 400))):
                corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                fine = [(corners[i][0] + (corners[(i + 1) % 4][0] - corners[i][0]) * k / 40, corners[i][1] + (corners[(i + 1) % 4][1] - corners[i][1]) * k / 40) for i in range(4) for k in range(40)]
                spots = [geo.project(camera, *p) for p in fine]
                cv2.fillPoly(frame, [np.array([s for s in spots if s and abs(s[0]) < 9000 and abs(s[1]) < 9000], np.int32)], color)
            self.back[camera] = np.clip(frame.astype(np.int16) + self.noise.reshape(height, width, 1), 0, 255).astype(np.uint8)
        return self.back[camera].copy()

    def item(self, frame, camera, product, bad, x, y, blur=False):
        art = self.sprites[product, bad]
        h, w = art.shape[:2]
        half_l, half_w = h / SPRITE / 2, w / SPRITE / 2
        picture = self.cv2.GaussianBlur(art[..., :3], (0, 0), 6) if blur else art[..., :3]
        # 圖片的上方朝上游（X 小）；主鏡頭畫面的左邊是 Y 大的那一側
        flip = geo.project("main", x, y + 1)[0] < geo.project("main", x, y)[0]
        ya, yb = (y + half_w, y - half_w) if flip else (y - half_w, y + half_w)
        corners = [(x - half_l, ya), (x - half_l, yb), (x + half_l, yb), (x + half_l, ya)]
        mask = art[..., 3]
        if blur:  # 沒看清楚：被擋住一半，長度對不上，辨識一張完整的都收不到
            mask = mask.copy()
            mask[int(h * 0.55):] = 0
        self.warp(frame, camera, picture, mask, corners)

    def cross(self, frame, camera, x, y):
        if camera == "main":
            paper, arm = 24, 9.0
        else:
            paper, arm = 34, 14.0
        n = int(paper * SPRITE)
        art = np.full((n, n, 3), 246, np.uint8)
        c, r, t = (n - 1) / 2, arm * SPRITE, 1.3 * SPRITE if camera != "main" else 0.7 * SPRITE
        yy, xx = np.mgrid[0:n, 0:n]
        ink = ((abs(xx - c) <= t / 2) & (abs(yy - c) <= r)) | ((abs(yy - c) <= t / 2) & (abs(xx - c) <= r))
        art[ink] = 25
        half = paper / 2
        self.warp(frame, camera, art, np.full((n, n), 255, np.uint8), [(x - half, y - half), (x - half, y + half), (x + half, y + half), (x + half, y - half)])

    def frame(self, camera, belt=(), still=None, crosses=(), at=None):
        at = time.time() if at is None else at
        frame = self.background(camera)
        for x, y in crosses:
            self.cross(frame, camera, x, y)
        for one in belt:
            x = World.x_of(one, at)
            if at >= one["born"] and 100 < x < 1300:
                self.item(frame, camera, one["product"], one["look"], x, one["y"], one.get("blur"))
        if still and still.get("at") == "belt":
            self.item(frame, camera, still["product"], still["bad"], still["x"], still["y"])
        how = self.back_out[geo.MOUNT[camera]]
        return frame if how is None else self.cv2.rotate(frame, how)
