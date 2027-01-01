"""鏡頭與辨識：三台鏡頭、在影像上找十字、叫辨識環境的程式做事。"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import cv2
import numpy as np

import geo

APP = Path(__file__).resolve().parent.parent
VISION_PYTHON = APP / ".venv-vision" / "Scripts" / "python.exe"
CONTROL = APP / "02_網頁" / "5174本機控制"
HIDE = subprocess.CREATE_NO_WINDOW


def child_env():
    # 不讓辨識套件自己上網（更新、統計），設定檔也放在 V4 裡
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "YOLO_OFFLINE": "true", "YOLO_AUTOINSTALL": "false", "YOLO_VERBOSE": "false", "YOLO_CONFIG_DIR": str(APP / "v4_data" / "yolo")}


def jpeg(frame, quality=88):
    return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


def smaller(frame, wide):
    """小畫面不用整張大圖：縮到 wide 寬，送得快。0 就是不縮。"""
    if not wide or frame.shape[1] <= wide:
        return frame
    return cv2.resize(frame, (wide, round(frame.shape[0] * wide / frame.shape[1])), interpolation=cv2.INTER_AREA)


def upright(frame, turn):
    """把橫躺的原始畫面轉正。turn：順時針幾度。"""
    how = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(turn)
    return frame if frame is None or how is None else cv2.rotate(frame, how)


def lane_lines(frame, matrix, lanes):
    """沒在運轉時，也把四道的邊畫上去。matrix：原始畫面的像素 → 皮帶 mm。顏色和運轉時一樣。"""
    high, wide = frame.shape[:2]
    corners = np.array([[[0, 0], [wide, 0], [wide, high], [0, high]]], float)
    along = cv2.perspectiveTransform(corners, np.asarray(matrix, float))[0][:, 0]
    out = frame.copy()
    for y in sorted({edge for lane in lanes.values() for edge in lane}):
        ends = cv2.perspectiveTransform(np.array([[[along.min(), y], [along.max(), y]]], float), np.linalg.inv(np.asarray(matrix, float)))[0]
        if np.isfinite(ends).all() and np.abs(ends).max() < 20000:
            a, b = (tuple(int(round(v)) for v in one) for one in ends)
            cv2.line(out, a, b, (0, 215, 255), 2, cv2.LINE_AA)
    return out


def turn_jpeg(data, turn):
    """辨識程式存的現況圖是原始方向；要轉的才重新壓一次。"""
    if not data or not turn:
        return data
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return None if frame is None else jpeg(upright(frame, turn), 78)


def _paper(gray, x, y):
    """點到的那張白紙的範圍（遮罩）。旁邊的鐵邊、別張紙都不算。"""
    _, parts = cv2.connectedComponents((gray > 150).astype(np.uint8))
    near = parts[max(0, y - 6):y + 7, max(0, x - 6):x + 7]
    near = near[near > 0]
    if not near.size:
        return None
    points = np.argwhere(parts == np.bincount(near).argmax())[:, ::-1].astype(np.int32)
    if len(points) < 60:
        return None
    mask = np.zeros(gray.shape, np.uint8)
    cv2.fillConvexPoly(mask, cv2.convexHull(points), 1)
    return cv2.erode(mask, np.ones((3, 3), np.uint8))


def _fraction(a, b, d):
    low = a + d - 2 * b
    return 0.0 if abs(low) < 1e-6 else float(np.clip(0.5 * (a - d) / low, -0.5, 0.5))


def find_cross(frame, pixel, radius=22):
    """點的附近有沒有十字；有就回傳中心（小數像素）。十字對中心對稱，所以拿自己和轉半圈的自己比，最像的地方就是中心。"""
    x, y = int(round(pixel[0])), int(round(pixel[1]))
    if not (4 <= x < frame.shape[1] - 4 and 4 <= y < frame.shape[0] - 4):
        return None
    size = 90
    gray = cv2.getRectSubPix(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (2 * size + 1, 2 * size + 1), (float(x), float(y)))
    mask = _paper(gray, size, size)
    if mask is None:
        return None
    white = float(np.median(gray[(mask > 0) & (gray > 150)]))
    ink = np.where(mask > 0, np.clip(white - gray.astype(np.float32) - 30, 0, None), 0).astype(np.float32)
    if ink.sum() < 1500:
        return None
    n = ink.shape[0]
    F = np.fft.rfft2(ink, (2 * n, 2 * n))
    same = np.fft.irfft2(F * F, (2 * n, 2 * n))
    r, c = np.unravel_index(same.argmax(), same.shape)
    if same[r, c] < 0.4 * float((ink**2).sum()) or not (0 < r < 2 * n - 1 and 0 < c < 2 * n - 1):
        return None
    dx = (c + _fraction(same[r, c - 1], same[r, c], same[r, c + 1]) - (n - 1)) / 2
    dy = (r + _fraction(same[r - 1, c], same[r, c], same[r + 1, c]) - (n - 1)) / 2
    found = [x + dx, y + dy]
    if np.hypot(found[0] - pixel[0], found[1] - pixel[1]) > radius:
        return None
    # 只有一條線、一團黑也對稱：中心要有墨，而且兩個方向都要伸得出去
    yy, xx = np.mgrid[-size:size + 1, -size:size + 1]
    weights = ink / ink.sum()
    xx, yy = xx - dx, yy - dy
    cov = np.array([[(weights * xx * xx).sum(), (weights * xx * yy).sum()], [(weights * xx * yy).sum(), (weights * yy * yy).sum()]])
    small, big = np.linalg.eigvalsh(cov)
    fill = (ink > 60).sum() / (np.pi * 4 * np.sqrt(max(small * big, 1e-6)))  # 十字很細，實心的一塊會填滿
    return [float(found[0]), float(found[1])] if small > 0.02 * big and fill < 0.75 else None


class SimCameras:
    fake = True

    def __init__(self, world, painter, ids=None, places=None):
        self.world, self.painter, self.on = world, painter, set()
        self.place = {key: where for where, key in (places or {}).items()}  # 識別碼 → 模擬裡這一台實際裝在哪
        self.ids = dict(ids or places or {})  # 哪個位置用哪一台；認設備可以改

    def _view(self, camera):
        return self.place.get(self.ids.get(camera), camera)

    def listing(self):
        """找得到的鏡頭：[(識別碼, 名稱)]。"""
        self.on.clear()
        return [(key, f"模擬鏡頭 {n + 1}") for n, key in enumerate(sorted(self.place)) if self.place[key] not in self.world.missing_cameras]

    def shot(self, key):
        return self.painter.frame(self.place[key], []) if key in self.place else None

    def scan(self, camera):
        time.sleep(0.4)
        self.on.discard(camera)
        if self._view(camera) in self.world.missing_cameras:
            return False
        self.on.add(camera)
        return True

    def refresh(self):
        """重新列一次有哪些鏡頭。"""

    def grab(self, camera):
        if camera not in self.on or self._view(camera) in self.world.missing_cameras:
            return None
        camera = self._view(camera)
        with self.world.lock:
            belt, still, crosses = list(self.world.belt), self.world.still, self.world.crosses.get(camera, {}).values()
            crosses = list(crosses)
        return self.painter.frame(camera, belt, still, crosses)

    latest = grab

    def awake(self, camera):
        return camera in self.on

    def view(self, camera):
        return camera in self.on

    def lend_main(self):
        """動態程式要自己開主鏡頭。"""

    def main_index(self):
        return 0

    def take_main_back(self):
        return True

    def close(self):
        self.on.clear()


def video_devices(listing):
    """ffmpeg 列出來的視訊裝置 → [(第幾台, 名稱, 識別碼)]。寫成 (none) 的也占一個號碼，和 OpenCV 數法一樣。"""
    rows, count, now = [], 0, None
    for line in listing.splitlines():
        name = re.search(r'"(.+)" \((video|audio, video|video, audio|none|audio)\)', line)
        if name:
            now = None if name[2] == "audio" else (count, name[1])
            count += now is not None
            continue
        path = re.search(r'Alternative name "(.+)"', line)
        if path and now:
            rows.append((*now, path[1]))
            now = None
    return rows


class RealCameras:
    """真鏡頭。用每台自己的識別碼認，不靠編號順序。
    三台接在同一個 USB 集線器，一起開會有一台破圖：所以一次只開正在用的那一台，其他台留最後一張。"""

    fake = False

    def __init__(self, ids):
        self.ids, self.open, self.lock = ids, {}, threading.RLock()  # ids：{"main": 識別碼}
        self.index, self.found = {}, None  # found：上次掃描時列出來的鏡頭；三台共用同一份，編號才不會中途變掉
        self.labels = {}
        self.known, self.still, self.lent = set(), {}, False  # 試開過的、關掉前最後一張、主鏡頭借給辨識程式了沒

    def listing(self):
        """認設備用：全部關掉，重新列出這台電腦上的鏡頭 [(識別碼, 名稱)]。"""
        self.refresh()
        return sorted(self.labels.items(), key=lambda row: row[1])

    def shot(self, key):
        """認設備用：把這一台打開拍一張就關。"""
        with self.lock:
            self._close_all()
            module, sources = self.found = self.found or self._sources()
            if key not in sources:
                return None
            capture = module.OpenCvDirectShowCamera(sources[key])
            try:
                if not (capture.isOpened() and self._warm(capture)):
                    return None
                ok, frame = capture.read()
                return frame if ok else None
            finally:
                capture.release()

    def refresh(self):
        with self.lock:
            self.close()
            self.found = self._sources()

    def _sources(self):
        import hashlib
        import sys
        if str(CONTROL) not in sys.path:
            sys.path.append(str(CONTROL))
        from robot_control_web import camera_sources
        found = video_devices(camera_sources._directshow_listing())
        key = lambda path: hashlib.sha256(path.encode()).hexdigest()[:16]
        self.labels = {key(path): label for _n, label, path in found}
        return camera_sources, {key(path): camera_sources.DirectShowCameraSource(n, label, path) for n, label, path in found}

    def scan(self, camera):
        """試開這一台；開得起來才算找到。"""
        with self.lock:
            self.lent = self.lent and camera != "main"
            ok = self._open(camera)
            (self.known.add if ok else self.known.discard)(camera)
            return ok

    def _open(self, camera):
        with self.lock:
            self._close_all()
            module, sources = self.found = self.found or self._sources()
            source = sources.get(self.ids[camera])
            if source is None:
                return False
            self.index[camera] = source.camera_id
            capture = module.OpenCvDirectShowCamera(source)
            ok = capture.isOpened() and self._warm(capture)
            if not ok:
                capture.release()
                return False
            entry = {"capture": capture, "frame": None, "at": 0.0, "stop": threading.Event()}
            entry["thread"] = threading.Thread(target=self._keep_reading, args=(entry,), daemon=True)
            entry["thread"].start()
            self.open[camera] = entry
            return True

    @staticmethod
    def _warm(capture, limit=5.0):
        """剛打開的鏡頭前幾張常是空的或全黑：最多等幾秒。一直很暗也算有畫面，讓人看得到是暗的。"""
        until, dark = time.monotonic() + limit, False
        while time.monotonic() < until:
            ok, frame = capture.read()
            if ok and frame is not None and frame.shape[:2] == (720, 1280):
                if frame.mean() > 5:
                    return True
                dark = True
            time.sleep(0.08)
        return dark

    @staticmethod
    def _keep_reading(entry):
        while not entry["stop"].is_set():
            ok, frame = entry["capture"].read()
            if ok:
                entry["frame"], entry["at"] = frame, time.monotonic()
            else:
                time.sleep(0.05)

    def awake(self, camera):
        """這一台現在開著，畫面是活的。"""
        return camera in self.open

    def view(self, camera):
        """換成看這一台：開它、關別台。剛關掉的不一定馬上開得起來，多試幾次。"""
        with self.lock:
            if camera in self.open:
                return True
            if camera not in self.known or (camera == "main" and self.lent):
                return False
            for wait in (0.0, 0.4, 1.0):
                time.sleep(wait)
                if self._open(camera):
                    return True
            return False

    def grab(self, camera):
        with self.lock:  # 等新的一張時，別人不能把它換掉
            if not self.view(camera):
                return None
            entry, asked = self.open[camera], time.monotonic()
            while time.monotonic() < asked + 2:
                if entry["at"] > asked:
                    return entry["frame"].copy()
                time.sleep(0.02)
            return None

    def latest(self, camera):
        """給人看的畫面：讀到的最後一張，不等。沒開著的給關掉前最後一張；開著卻超過 2 秒沒有新的，就當成沒畫面。"""
        entry = self.open.get(camera)
        if entry is None:
            return self.still.get(camera)
        fresh = entry is not None and entry["frame"] is not None and time.monotonic() - entry["at"] < 2
        return entry["frame"] if fresh else None

    def _close(self, camera):
        entry = self.open.pop(camera, None)
        if entry:
            entry["stop"].set()
            entry["thread"].join(3)
            entry["capture"].release()
            if entry["frame"] is not None:
                self.still[camera] = entry["frame"]

    def _close_all(self):
        for camera in list(self.open):
            self._close(camera)

    def lend_main(self):
        """主鏡頭給辨識程式用；其他台也關掉，USB 全留給它。"""
        with self.lock:
            self.lent = True
            self._close_all()

    def main_index(self):
        """開辨識前重新問一次主鏡頭是幾號：插拔過 USB，編號會換，不能用之前記的。找不到回傳 None。"""
        with self.lock:
            self._close("main")
            self.found = self._sources()
            source = self.found[1].get(self.ids["main"])
            self.index["main"] = source and source.camera_id
            return self.index["main"]

    def take_main_back(self):
        """辨識程式剛放開鏡頭，馬上開不一定開得起來：多試幾次，不要害手臂整套重連。"""
        for wait in (0.0, 0.6, 1.5):
            time.sleep(wait)
            if self.scan("main"):
                return True
        return False

    def close(self):
        with self.lock:
            self._close_all()
            self.known, self.still, self.lent = set(), {}, False


class Detector:
    """待命的辨識程式；當掉或太久沒回就重開。"""

    def __init__(self):
        self.lock, self.child = threading.Lock(), None

    def ask(self, model, frame=None, conf=0.25, limit=60):
        with self.lock:
            path = None
            try:
                if self.child is None or self.child.poll() is not None:
                    self.child = subprocess.Popen([str(VISION_PYTHON), str(Path(__file__).resolve().parent / "detector.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                  encoding="utf-8", env=child_env(), cwd=str(Path(__file__).resolve().parent), creationflags=HIDE)
                job = {"model": str(model), "conf": conf}
                if frame is not None:
                    handle, path = tempfile.mkstemp(suffix=".png", prefix="v4-")
                    os.close(handle)
                    cv2.imencode(".png", frame)[1].tofile(path)
                    job["image"] = path
                self.child.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
                self.child.stdin.flush()
                box = []
                reader = threading.Thread(target=lambda: box.append(self.child.stdout.readline()), daemon=True)
                reader.start()
                reader.join(limit)
                if not box or not box[0]:
                    self.close()
                    return {"ok": False, "error": "辨識程式沒有回應"}
                return json.loads(box[0])
            except (OSError, ValueError) as error:
                self.close()
                return {"ok": False, "error": str(error)}
            finally:
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass

    def close(self):
        if self.child is not None and self.child.poll() is None:
            self.child.kill()
        self.child = None


FLAT = 3.4  # 攤平後每 mm 幾個像素，接近主鏡頭看到的大小


def find_item(detector, model, frame, matrix, center, name, y_range):
    """側邊鏡頭斜著看，先照校正攤平成從上往下看，再辨識。回傳皮帶上的 [x, y]；找不到是 None。"""
    x0, y0 = center[0] - 120, center[1] - 100
    size = (int(200 * FLAT), int(240 * FLAT))  # 畫面往右是 Y、往下是 X，和主鏡頭一樣
    back = np.array([[0, 1 / FLAT, x0], [1 / FLAT, 0, y0], [0, 0, 1]])  # 攤平的像素 → 皮帶 mm
    flat = cv2.warpPerspective(frame, np.linalg.inv(back) @ np.asarray(matrix, float), size, flags=cv2.INTER_LINEAR)
    got = detector.ask(model, flat, 0.3)
    if not got["ok"]:
        return None
    best = None
    for one in got["found"]:
        if one["name"] != name:
            continue
        u, v = (one["box"][0] + one["box"][2]) / 2, (one["box"][1] + one["box"][3]) / 2
        x, y = geo.to_world(back, (u, v))
        if y_range[0] - 5 <= y <= y_range[1] + 5 and (best is None or one["conf"] > best[0]):
            best = (one["conf"], [round(x, 1), round(y, 1)])
    return best and best[1]


FINISHED = re.compile(r"^\[完成\] (\S+) 未判定 道=(\S+) ID=\d+ 完整畫面=0/\d+ .*EID=(\S+)")


def never_clear(text):
    """有看到、但一張完整畫面都沒有的物品：08 不會送位置，只印一行。回傳 {event_id, lane, product}。"""
    found = FINISHED.match(text)
    return found and {"event_id": found[3], "product": found[1], "lane": None if found[2] == "None" else found[2], "status": "UNDECIDED"}


class Vision:
    """一次辨識：跑 08 的 vision_trigger.py。on_message 收到它要傳給手臂的每一包。"""

    shown = None  # 給過網頁的最後一張

    def __init__(self, config, out, world_file, on_message, on_exit):
        self.out, self.on_message, self.on_exit = Path(out), on_message, on_exit
        self.ready, self.heard, self.stopping, self.lines = threading.Event(), time.time(), False, []
        self.out.mkdir(parents=True, exist_ok=True)
        for old in ("stop", "window"):
            (self.out / old).unlink(missing_ok=True)
        command = [str(VISION_PYTHON), str(Path(__file__).resolve().parent / "run_vision.py"), "--config", str(config), "--out", str(out), "--parent", str(os.getpid())]
        if world_file:
            command += ["--world", str(world_file)]
        self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", env=child_env(), cwd=str(self.out), creationflags=HIDE)
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        for line in self.child.stdout:
            line = line.rstrip()
            self.heard = time.time() if line.startswith("@V4") else self.heard
            if line.startswith("@V4 "):
                message = json.loads(line[4:])
                if message["type"] == "heartbeat":
                    self.ready.set()
            else:
                self.lines = [*self.lines[-60:], line]
                message = {"type": "line", "text": line}
            if not self.stopping:
                try:
                    self.on_message(message)
                except Exception as error:  # noqa: BLE001 - 一包壞資料不能讓收訊停掉
                    print("[辨識訊息]", repr(error))
        self.child.wait()
        self.ready.set()
        if not self.stopping:
            self.on_exit(self.child.returncode)

    @property
    def alive(self):
        return self.child.poll() is None

    def wait_ready(self, limit=90, abort=None):
        until = time.monotonic() + limit
        while not self.ready.wait(0.1) and time.monotonic() < until:
            if abort is not None and abort.is_set():
                return False
        return self.alive and self.ready.is_set()

    def live(self):
        """最新的一張。正好在換檔讀不到時，給上一張，畫面才不會斷。"""
        try:
            self.shown = (self.out / "live.jpg").read_bytes()
        except OSError:
            pass
        return self.shown

    def window(self):
        """把畫面另開成桌面視窗。"""
        (self.out / "window").touch()

    def stop(self):
        self.stopping = True
        if self.alive:
            (self.out / "stop").touch()
            try:
                self.child.wait(8)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(5)
