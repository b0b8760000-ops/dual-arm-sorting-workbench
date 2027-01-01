"""在辨識環境裡跑 08 的 vision_trigger.py，程式內容不改，只換掉四個對外的地方：
  鏡頭（模擬模式）、桌面視窗（改成一張張 JPEG）、傳給手臂的訊息（改成印一行 @V4）、輸出資料夾（每次運轉各自一個）。
另外在外面多一層：只露出一角的框先不交給它（見 only_after_whole）。
用法：python run_vision.py --config 設定檔 --out 資料夾 [--world 模擬現場檔]
"""
import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "08_動態吸取")]

parser = argparse.ArgumentParser()
parser.add_argument("--config", required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--world")
parser.add_argument("--parent", type=int, required=True, help="後端的程序編號")
args = parser.parse_args()
out = Path(args.out)
out.mkdir(parents=True, exist_ok=True)
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)


def leave_with_parent():
    """後端不見了就跟著結束，不留下占著鏡頭的程式。
    等的是後端那個程序，不是讀 stdin：在 Windows 讀著 stdin 時載入 numpy／torch 會整個卡住。"""
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, args.parent)  # SYNCHRONIZE
    if handle:
        kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
    os._exit(3)


threading.Thread(target=leave_with_parent, daemon=True).start()

import cv2  # noqa: E402
import vision_trigger as program  # noqa: E402

tell_lock = threading.Lock()


def tell(message):
    with tell_lock:
        print("@V4 " + json.dumps(message, ensure_ascii=False), flush=True)


class Link:
    def __init__(self, *_):
        self.sent = 0

    def send(self, message):
        self.sent += 1
        tell(message)


class SimCamera:
    """照後端寫下的現場，畫出主鏡頭這一刻看到的樣子。約 25 張／秒。"""

    def __init__(self, *_):
        import simworld
        self.painter = simworld.Painter(str(HERE / "assets"))
        self.path, self.stamp, self.now, self.next = args.world, None, {"belt": [], "missing": []}, 0.0

    def look(self):
        try:
            now = os.stat(self.path)
            stamp = (now.st_mtime_ns, now.st_size, now.st_ino)  # 連著寫兩次時，時間可能一樣
            if stamp != self.stamp:
                self.now = json.loads(Path(self.path).read_text(encoding="utf-8"))
                self.stamp = stamp
        except (OSError, ValueError):
            pass  # 正好在寫，用上一次的
        return self.now

    def isOpened(self):
        return "main" not in self.look()["missing"]

    def read(self):
        now = time.time()
        if self.next > now:
            time.sleep(self.next - now)
        self.next = max(now, self.next) + 0.04
        if not self.isOpened():
            return False, None
        return True, self.painter.frame("main", self.look()["belt"])

    def set(self, *_):
        return True

    def get(self, *_):
        return 0.0

    def release(self):
        pass


if args.world:
    import v4_guard
    if v4_guard.real():
        raise SystemExit("真設備模式不能用模擬鏡頭")
    cv2.VideoCapture = SimCamera

fresh, latest = threading.Event(), [None]


desk = {"show": cv2.imshow, "key": cv2.waitKey, "on": False}
TITLE = "V4 main camera"


def desktop(frame):
    """人要另開視窗時，直接畫在桌面，每一張都畫，不經過網頁。按視窗的 X 就關掉。"""
    asked = out / "window"
    try:
        if desk["on"] and cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
            desk["on"] = False
            asked.unlink(missing_ok=True)
        elif asked.exists():
            if not desk["on"]:
                cv2.namedWindow(TITLE, cv2.WINDOW_NORMAL)
                cv2.resizeWindow(TITLE, 960, 540)
                desk["on"] = True
            desk["show"](TITLE, frame)
            desk["key"](1)
    except (cv2.error, OSError):
        desk["on"] = False  # 視窗開不起來，不能讓辨識跟著停


def imshow(_title, frame):
    desktop(frame)
    latest[0] = frame.copy()  # 只交出去，壓圖、存檔在另一條線做，不拖慢辨識
    fresh.set()


def paint():
    """給網頁看的畫面：每秒最多約 22 張，永遠畫最新的一張。"""
    while True:
        fresh.wait()
        fresh.clear()
        begun = time.monotonic()
        ok, data = cv2.imencode(".jpg", latest[0], [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            temp = out / "live.tmp"
            try:
                temp.write_bytes(data.tobytes())
                os.replace(temp, out / "live.jpg")
            except OSError:
                pass  # 網頁正好在讀，等下一張
        time.sleep(max(0.0, 0.045 - (time.monotonic() - begun)))


threading.Thread(target=paint, daemon=True).start()


def only_after_whole():
    """物品剛露出一角時可能被認成另一種。08 用第一眼的名字定案，之後名字對不上的畫面全部不算，
    整件就不見了，也不留紀錄。所以還碰著畫面邊緣、又沒有整個進來過的框，先不交給 08。"""
    import torch
    from ultralytics import YOLO
    margin = int(json.loads(Path(args.config).read_text(encoding="utf-8-sig"))["vision"].get("edge_margin_px", 5))
    track, whole = YOLO.track, set()

    def careful(self, picture, *more, **options):
        results = track(self, picture, *more, **options)
        boxes = results[0].boxes
        if boxes is not None and boxes.id is not None and len(boxes):
            height, width = picture.shape[:2]
            for tid, (x0, y0, x1, y1) in zip(boxes.id.int().tolist(), boxes.xyxy.tolist()):
                if x0 > margin and y0 > margin and x1 < width - margin and y1 < height - margin:
                    whole.add(tid)
            keep = [tid in whole for tid in boxes.id.int().tolist()]
            if not all(keep):
                results[0].boxes = boxes[torch.tensor(keep)]
        return results

    YOLO.track = careful


def live_conf():
    """信心值可以邊看邊調：後端把新的值寫進 conf.json，這裡每半秒看一次。08 的程式不改，
    物品的門檻它每張都從設定讀；瑕疵的門檻它開頭就抄走了，所以在交給它算之前換成現在的。"""
    file, load, assign, now = out / "conf.json", program.load_config, program.assign_defects, {"cfg": None, "defect": None, "stamp": None}

    def loaded(path=None):
        now["cfg"] = load(path)
        return now["cfg"]

    def assigned(products, defects, thresholds=None, default=0.25):
        return assign(products, defects, now["defect"] or thresholds, default)

    def watch():
        while True:
            time.sleep(0.5)
            try:
                stamp = file.stat().st_mtime_ns
                if stamp != now["stamp"] and now["cfg"]:
                    got = json.loads(file.read_text(encoding="utf-8"))
                    now["cfg"]["vision"]["product_threshold"], now["defect"], now["stamp"] = float(got["item"]), {key: float(value) for key, value in got["defect"].items()}, stamp
            except (OSError, ValueError, KeyError):
                pass  # 沒有這個檔，或正好在寫

    program.load_config, program.assign_defects = loaded, assigned
    threading.Thread(target=watch, daemon=True).start()


only_after_whole()
live_conf()
cv2.imshow, cv2.waitKey, cv2.destroyAllWindows = imshow, lambda *_: -1, lambda: None
program.ArmLink = Link
program.BASE_DIR, program.OUTPUT_CSV, program.FAILED_JSONL = out, out / "vision_result.csv", out / "failed_uploads.jsonl"
sys.argv = ["vision_trigger.py", "--config", args.config, "--no-upload", "--stop-file", str(out / "stop")]
program.main()
