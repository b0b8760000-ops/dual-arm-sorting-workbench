"""校正分組、進度、寫入設定。每一組各自一個資料夾；「原本」那組唯讀，任何情況都不改它。

資料夾：v4_data/{sim|real}/
  progress.json          畫面的進度（八關、分組）
  proof.json             後端自己量過、算過的紀錄。寫設定前拿它核對進度裡的數字，對不上就不寫
  groups/original/       原本那組（真：D 槽設定的複本；模擬：照模擬現場產生）＋雜湊
  groups/new-N/          config.json（08 的格式）、cameras.json（鏡頭換算）、history/（每次寫入前的那一份）
  runs/<代號>/           每次運轉自己的設定、截圖、結果

畫面給的座標一律從鐵邊量；原本那組從綠帶邊量，換算只在這裡做。
"""

import copy
import hashlib
import json
import math
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path

import geo

APP = Path(__file__).resolve().parent.parent
PICKING = APP / "08_動態吸取"
CONTROL = APP / "02_網頁" / "5174本機控制"
CAMERA_ID = {"main": "e7da593d77fcf42b", "left": "03d569cd02d2c8fa", "right": "8104322c0d82309c"}
STAGES = ("connect", "manual", "camera", "arm", "static", "vision", "timing", "dynamic")
OPTIONAL = ("static",)  # 可做可不做：沒做、略過、要重驗都不擋後面
SAVED = ("config.json", "cameras.json", "stages.json")  # 每次寫入一起留的三個檔
WORD = {"travel": "搬運速度", "down": "下降速度", "hover": "等待高度", "safe": "搬運高度", "radius": "最小半徑"}
KEEP = ("camera", "arm", "vision")  # 通過時要留底的關
ORIGINAL = {"source": "original"}  # 「載入原本的」記號：這一台鏡頭／這一支手臂用原本那組的數字。一個字都不能多
NEVER_SKIP = 10.0  # 輸送帶是定速，鏡頭測速不準：差多少都不跳過（08 的程式照這個比例比，等於不比）
# 運轉設定可以調的範圍。速度是 mm/秒，其餘 mm。08 的上限：平移 80、下降 50
CONF = {"item": (0.2, 0.9), "eraser": (0.1, 0.9), "tape": (0.1, 0.9)}
CONF_WORD = {"item": "物品信心值", "eraser": "橡皮擦瑕疵信心值", "tape": "立可帶瑕疵信心值"}
TUNE = {"travel": (20, 80), "down": (10, 50), "hover": (25, 60), "safe": (80, 120), "radius": (110, 170)}
SIM_ROI = [0, 20, 1280, 715]  # 模擬主鏡頭比真的看得長一點：真的那台立可帶完整入鏡只有約 1 秒，量速度會抖


def write_json(path, data):
    """先寫到旁邊再換上去：寫到一半斷電，舊的還在。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())
    for last in range(40):
        try:
            os.replace(temp, path)
            return
        except PermissionError:  # 別人剛好在讀
            if last == 39:
                raise
            time.sleep(0.01)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Damaged(RuntimeError):
    """存檔壞了或不見了：不猜、不從頭來，先停下來讓人決定。"""


def write_kept(path, data):
    """要緊的存檔：換掉之前，把上一份好的留在旁邊（.bak）。"""
    path = Path(path)
    if read_json(path) is not None:
        shutil.copyfile(path, path.with_name(path.name + ".bak.tmp"))
        os.replace(path.with_name(path.name + ".bak.tmp"), path.with_name(path.name + ".bak"))
    write_json(path, data)


def read_kept(path, default=None):
    """讀 write_kept 寫的檔。壞了就用上一份好的；兩份都不行就說壞了，不當成沒存過。"""
    path = Path(path)
    spare = path.with_name(path.name + ".bak")
    got = read_json(path)
    if got is not None:
        return got
    if not path.exists() and not spare.exists():
        return default
    old = read_json(spare)
    if old is None:
        raise Damaged(f"存檔讀不出來：{path}")
    if path.exists():
        shutil.copyfile(path, path.with_name(f"{path.name}.壞掉的-{time.strftime('%Y%m%d-%H%M%S')}"))
    print(f"[存檔] {path.name} 讀不出來，改用上一份", flush=True)
    write_json(path, old)
    return old


def plain(value):
    """網頁存檔會把 60.0 寫成 60、-0.0 寫成 0；比對前先變成同一種寫法。"""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    return float(value) + 0.0


def digest(data):
    raw = data if isinstance(data, bytes) else json.dumps(plain(data), sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def close(a, b, gap):
    try:
        return all(math.isfinite(x) and math.isfinite(y) and abs(x - y) <= gap for x, y in zip(a, b, strict=True))
    except TypeError:
        return False


def affine_of(config, arm):
    """從 08 設定裡的點位與斜率，還原「皮帶 mm → 手臂」。"""
    row = config["arms"][arm]
    lane = row["lanes"][geo.INNER[arm]]
    (xa, ya), (xb, yb) = row["world_x_slope"], row["world_y_slope"]
    X, Y = row["pick_x_mm"], lane["world_y"]
    return [[xa, xb, lane["x"] - xa * X - xb * Y], [ya, yb, lane["y"] - ya * X - yb * Y]]


class Store:
    def __init__(self, root, real):
        self.root, self.real, self.lock = Path(root) / ("real" if real else "sim"), real, threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.original = self.root / "groups" / "original"
        if not (self.original / "manifest.json").exists():
            self._make_original()
        self.check_original()
        self._base = None
        self._finish()
        self.progress = read_kept(self.root / "progress.json")
        self.proof = read_kept(self.root / "proof.json", {})
        if self.progress is None and (self.proof or any((self.root / "groups").glob("new-*"))):
            raise Damaged(f"量過的校正還在，但進度檔不見了：{self.root / 'progress.json'}")
        self.site = read_kept(self.root / "site.json", {}) or {}  # 這個現場的設定：鐵邊到綠帶、每台鏡頭轉幾度

    # ---- 一次換好幾個檔 ----
    def _commit(self, rows):
        """rows：{相對路徑: 內容}。先把整份要換的寫成一個檔，再一個一個換；中途停電，下次開機照這一份補完，不會新舊各半。"""
        self._finish()
        write_json(self.root / "pending.json", rows)
        self._finish()

    def _finish(self):
        waiting = self.root / "pending.json"
        for name, data in (read_json(waiting) or {}).items():
            (write_kept if "/" not in name else write_json)(self.root / name, data)
        waiting.unlink(missing_ok=True)

    # ---- 原本那組 ----
    def _make_original(self):
        self.original.mkdir(parents=True, exist_ok=True)
        config = read_json(PICKING / "config.json")
        if self.real:
            # 動態設定與鏡頭換算照原樣留一份；其他校正檔也留，方便對照
            shutil.copyfile(PICKING / "config.json", self.original / "config.json")
            shutil.copyfile(CONTROL / "overhead_measurement_calibrations.json", self.original / "cameras.json")
            for name in ("right_arm_web_world_to_robot_affine.json", "right_arm_web_teaching_points.json", "right_arm_web_box_poses.json"):
                shutil.copyfile(CONTROL / name, self.original / name)
            shutil.copytree(CONTROL / "arms" / "left", self.original / "arms_left", dirs_exist_ok=True)
        else:
            config, cameras = self._sim_original(config)
            write_json(self.original / "config.json", config)
            write_json(self.original / "cameras.json", cameras)
        files = {str(p.relative_to(self.original)).replace("\\", "/"): digest(p.read_bytes()) for p in sorted(self.original.rglob("*")) if p.is_file()}
        write_json(self.original / "manifest.json", {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "files": files})
        for path in self.original.rglob("*"):
            if path.is_file():
                os.chmod(path, stat.S_IREAD)

    def _sim_original(self, template):
        """模擬現場裡「早就校正好」的一組，Y 從綠帶邊量。"""
        import simworld
        lanes = {lane: (y0 - geo.RAIL, y1 - geo.RAIL) for lane, (_arm, y0, y1) in geo.LANES.items()}
        parts = {}
        for arm in geo.ARMS:
            matrix = geo.drawn_affine(arm, "belt")
            own = [lane for lane, (who, _, _) in geo.LANES.items() if who == arm]
            parts[arm] = {"matrix": matrix, "pickX": geo.BASE[arm]["pickX"], "heights": {lane: simworld.CONTACT[lane] for lane in own},
                          "bins": {p: geo.apply_affine(matrix, (x, y - geo.RAIL)) for (who, p), (x, y) in geo.BINS.items() if who == arm}}
        config = self.fill(template, lanes, parts, belt=24.46, lead={"right": 1.0, "left": 1.0})
        cameras = {"version": 1, "devices": {}}
        for camera in geo.CAMERAS:
            points = [{"pixel": geo.retwist(geo.project(camera, x, y), geo.MOUNT[camera], 0), "world": (x, y - geo.RAIL)} for x, y in geo.CROSSES[camera].values()]
            cameras["devices"][CAMERA_ID[camera]] = {"device_id": CAMERA_ID[camera], "frame_size": list(geo.FRAME), "homography": geo.matrix_of(geo.fit_homography(points))}
        return config, cameras

    def check_original(self):
        """原本那組和當初收進來時一不一樣。被動過就不啟動，不猜。"""
        manifest = read_json(self.original / "manifest.json", {"files": {}})
        now = {str(p.relative_to(self.original)).replace("\\", "/"): digest(p.read_bytes()) for p in self.original.rglob("*") if p.is_file() and p.name != "manifest.json"}
        if now != manifest["files"]:
            raise RuntimeError(f"「原本」那組的檔案被改過：{self.original}")
        return now

    # ---- 組成 08 的設定 ----
    def fill(self, template, lanes, parts, belt, lead, model=None, cycle=None):
        """template 是 08 的設定；只換量到的欄位，其餘照舊。"""
        config = copy.deepcopy(template)
        config["belt"].update(speed_mm_s=round(float(belt), 3), speed_tolerance_ratio=NEVER_SKIP)
        config["timing"].update(use_item_speed=False, item_speed_weight=0.0)  # 到達時間只用固定帶速
        for row in config["lanes"]:
            row["y_min_mm"], row["y_max_mm"] = (round(float(v), 3) for v in lanes[row["id"]])
        for arm, part in parts.items():
            row, matrix = config["arms"][arm], part["matrix"]
            row["pick_x_mm"] = round(float(part["pickX"]), 3)
            row["world_x_slope"], row["world_y_slope"] = [round(r[0], 8) for r in matrix], [round(r[1], 8) for r in matrix]
            for lane, z in part["heights"].items():
                middle = sum(lanes[lane]) / 2
                x, y = geo.apply_affine(matrix, (part["pickX"], middle))
                row["lanes"][lane] = {"world_y": round(middle, 3), "x": round(x, 3), "y": round(y, 3), "belt_z": round(float(z), 3)}
            row["ng_boxes"] = {geo.CLASS_OF[p]: {"x": round(float(at[0]), 3), "y": round(float(at[1]), 3)} for p, at in part["bins"].items()}
            row["enabled"], row["stage1_dry_verified"] = True, False
            if not self.real:
                row["heights_above_belt_mm"]["release"] = 90
        self.set_lead(config, lead)
        config["vision"]["model_path"] = str(model or PICKING / "best (9).pt")
        if not self.real:
            config["camera"].update(index=0, roi=list(SIM_ROI))
        config["render"]["enabled"] = False  # V4 不往外送資料
        return config

    @staticmethod
    def set_lead(config, lead):
        config["timing"]["lead_time_s"] = round(float(lead["right"]), 3)
        config["timing"]["left_lead_offset_s"] = round(float(lead["left"]) - float(lead["right"]), 3)

    # ---- 進度 ----
    def save_progress(self, progress):
        with self.lock:
            if not isinstance(progress, dict) or not isinstance(progress.get("stages"), dict) or not isinstance(progress.get("groups"), list):
                raise geo.Refused("bad-request")
            if progress != self.progress:
                before, group = {stage: self.row(stage).get("status") for stage in KEEP}, self.group
                write_kept(self.root / "progress.json", progress)  # 先寫成功才算數；寫不進去時，重送也不會被當成存過了
                self.progress = progress
                if group == self.group and any(self.row(stage).get("status") == "passed" != before[stage] for stage in KEEP):
                    self._remember()

    def _remember(self):
        """一關通過的那一刻留底：別組可能載入這些數字，這一組之後重做，那一組還要對得上。移動途中的位置不留。"""
        mine = self.proof.get(self.group, {})
        now = {key: value for key, value in mine.items() if key == "model" or key.startswith(("camera.", "aim."))}
        if now and now not in mine.get("_kept", []):
            new = {**self.proof, self.group: {**mine, "_kept": [*mine.get("_kept", [])[-9:], now]}}
            write_kept(self.root / "proof.json", new)
            self.proof = new

    @property
    def group(self):
        name = (self.progress or {}).get("group") or "new-1"
        return name if re.fullmatch(r"original|new-\d{1,4}", str(name)) else "new-1"

    def row(self, stage):
        return ((self.progress or {}).get("stages") or {}).get(stage) or {}

    def data(self, stage, last=True):
        row = self.row(stage)
        return row.get("data") or (last and (row.get("last") or {}).get("data")) or {}

    def passed(self, upto="dynamic"):
        """upto 前面該做的關是不是都過了。"""
        return all(self.row(stage).get("status") == "passed" for stage in STAGES[:STAGES.index(upto)] if stage not in OPTIONAL)

    # ---- 後端自己的紀錄 ----
    def prove(self, key, value):
        with self.lock:
            new = {**self.proof, self.group: {**self.proof.get(self.group, {}), key: value}}
            write_kept(self.root / "proof.json", new)
            self.proof = new

    def proven(self, key):
        """這一組量過的；重做時從別組複製來的，往原來那組找。「從頭做一組」沒有來源，不拿別組的。"""
        groups, name, seen = {one.get("id"): one for one in (self.progress or {}).get("groups", [])}, self.group, set()
        while name and name not in seen:
            seen.add(name)
            if key in self.proof.get(name, {}):
                return self.proof[name][key]
            if name == "original":  # 原本那組自己沒有紀錄：用它檔案裡的，不拿別組調過的
                return None
            if "from" not in groups.get(name, {}):  # 舊存檔沒記來源
                return next((rows[key] for rows in reversed(list(self.proof.values())) if key in rows), None)
            name = groups[name]["from"]
        return None

    def proven_any(self, key, fits):
        """紀錄裡有沒有一筆和這個數字相符（重做、換組後可能在別組）。"""
        rows = [self.proof.get(self.group, {})] + [rows for name, rows in self.proof.items() if name != self.group]
        return any((key in rows_ and fits(rows_[key])) or any(key in one and fits(one[key]) for one in rows_.get("_kept", [])) for rows_ in rows)

    # ---- 讀校正 ----
    @property
    def rail(self):
        """原本那組的 Y（從鐵邊內側量）換成裡面算的 Y 要加多少。固定的：量到的鐵邊只用來畫圖和貼十字。"""
        return geo.RAIL

    @property
    def lower(self):
        """真手臂的底線再放低幾 mm。只有現場確定架子變低、紙還很鬆卻說「會壓到」時才填。"""
        own = self.site.get("z_lower_mm")
        return float(own) if isinstance(own, (int, float)) and 0 <= own <= 15 else 0.0

    def wiring(self):
        """這個現場哪個位置用哪一台鏡頭、哪支手臂接哪個序列埠。沒認過就是原本寫好的。"""
        own = self.site.get("wiring") or {}
        ports = {arm: self.original_config()["arms"][arm]["port"] for arm in geo.ARMS}
        return {"cameras": {**CAMERA_ID, **(own.get("cameras") or {})}, "ports": {**ports, **(own.get("ports") or {})}}

    def set_wiring(self, wiring):
        with self.lock:
            new = {**self.site, "wiring": wiring}
            write_kept(self.root / "site.json", new)
            self.site = new

    def turn(self, camera):
        """這台鏡頭的原始畫面要順時針轉幾度才是正的。"""
        own = (self.site.get("turn") or {}).get(camera)
        return own if own in geo.TURNS else geo.MOUNT[camera]

    def set_turn(self, camera, turn):
        with self.lock:
            new = {**self.site, "turn": {**(self.site.get("turn") or {}), camera: turn}}
            write_kept(self.root / "site.json", new)
            self.site = new

    def shift(self):
        """裡面算的 Y 換成人看到的、寫給 08 的，要減多少。每一組都一樣。"""
        return self.rail

    def inherited(self, stage):
        """這一關沿用原本那組的（自己沒有重量過）。"""
        row = self.row(stage)
        return row.get("status") in ("passed", "recheck") and not self.data(stage)

    def part(self, stage, name):
        """第 3、4 關裡的一台鏡頭／一支手臂：(自己量的, 是不是用原本那組的)。記號寫壞的當成沒校正，不猜。"""
        own = self.data(stage).get(name)
        if own == ORIGINAL:
            return {}, True
        if own and (not isinstance(own, dict) or "source" in own):
            return {}, False
        return own or {}, not own and self.inherited(stage)

    def original_config(self):
        """原本那組的設定，只讀不改（那個檔是唯讀的，讀一次就好）。"""
        self._base = self._base or read_json(self.original / "config.json")
        return self._base

    def group_file(self, name):
        path = self.root / "groups" / self.group / name
        return path if path.exists() else None

    def _old_camera(self, camera, shift):
        """原本那組的鏡頭換算，改成從「鐵邊往內 shift」量。"""
        import numpy as np
        matrix = read_json(self.original / "cameras.json")["devices"][CAMERA_ID[camera]]["homography"]
        return (np.array([[1, 0, 0], [0, 1, self.rail - shift], [0, 0, 1]]) @ np.array(matrix, float)).tolist() if self.rail != shift else matrix

    @staticmethod
    def _raw_matrix(model):
        """標點時的畫面已經轉正；換成「原始畫面 → 皮帶 mm」，08 的程式看的是原始畫面。"""
        import numpy as np
        turn, matrix = model.get("turn"), geo.matrix_of(model)
        return (np.array(matrix) @ geo.turn_matrix(int(turn))).tolist() if turn in geo.TURNS and turn else matrix

    def camera_matrix(self, camera, raw=False):
        """畫面像素 → 皮帶 mm（從鐵邊量）；還沒校正是 None。預設是轉正後的畫面，raw 是鏡頭原始畫面。"""
        import numpy as np
        own, old = self.part("camera", camera)
        matrix = self._raw_matrix(own["model"]) if own.get("model") else self._old_camera(camera, 0.0) if old else None
        if matrix is None or raw or not self.turn(camera):
            return matrix
        return (np.array(matrix) @ np.linalg.inv(geo.turn_matrix(self.turn(camera)))).tolist()

    def arm_part(self, arm):
        """這支手臂在這一組的校正（從鐵邊量）；缺什麼就是 None。"""
        own, old = self.part("arm", arm)
        if old:
            config = self.original_config()
            row, (a, b) = config["arms"][arm], affine_of(config, arm)
            return {"matrix": [[a[0], a[1], a[2] - a[1] * self.rail], [b[0], b[1], b[2] - b[1] * self.rail]], "pickX": row["pick_x_mm"],
                    "heights": {lane: spot["belt_z"] for lane, spot in row["lanes"].items()}, "bins": {geo.PRODUCT_OF[k]: [v["x"], v["y"]] for k, v in row["ng_boxes"].items()}}
        matrix = geo.fit_affine(own["points"]) if own.get("points") else None
        return {"matrix": matrix, "pickX": own.get("pickX"), "heights": own.get("heights"), "bins": {p: row["arm"] for p, row in (own.get("bins") or {}).items()} or None}

    def lanes(self):
        """四道，從鐵邊量。"""
        own = self.data("camera").get("lanes")
        if own:
            return {lane: tuple(map(float, own[lane])) for lane in geo.LANES}
        if any(self.part("camera", one)[1] for one in geo.CAMERAS):  # 有一台用原本的，四道也用原本的
            return {row["id"]: (row["y_min_mm"] + self.rail, row["y_max_mm"] + self.rail) for row in self.original_config()["lanes"]}
        return {lane: row[1:] for lane, row in geo.LANES.items()}

    def matrix(self, arm):
        """皮帶 mm（從鐵邊量）→ 手臂。(換算, 是不是這一組量好的)。還沒量就用原本那組的，只能當大概。"""
        own = self.arm_part(arm)["matrix"]
        if own is not None:
            return own, True
        a, b = affine_of(self.original_config(), arm)
        return [[a[0], a[1], a[2] - a[1] * self.rail], [b[0], b[1], b[2] - b[1] * self.rail]], False

    def frames(self):
        """手動「座標」用的換算：和真的走位用同一份。"""
        rows = {}
        for arm in geo.ARMS:
            matrix, own = self.matrix(arm)
            rows[arm] = {"matrix": matrix, "own": own, "lanes": [{"id": lane, "y": round(sum(span) / 2, 2), "z": self.surface(arm, sum(span) / 2)} for lane, span in self.lanes().items() if geo.LANE_ARM[lane] == arm]}
        return rows

    def surface(self, arm, y):
        """皮帶面在手臂座標的高度：這一組量過就用，沒有就用原本那組的。"""
        config, lanes = self.original_config(), self.lanes()
        lane = min((one for one in geo.LANES if geo.LANE_ARM[one] == arm), key=lambda one: abs(sum(lanes[one]) / 2 - y))
        heights = self.part("arm", arm)[0].get("heights") or {}
        return float(heights.get(lane, config["arms"][arm]["lanes"][lane]["belt_z"]))

    def model(self):
        """選過的模型在哪裡。先找自己與來源那幾組，再找別組；都沒有就退回，不默默換成預設的。"""
        chosen, usual = self.data("vision").get("model"), PICKING / "best (9).pt"
        if not chosen:
            return str(usual)
        rows = [self.proven("model"), *(got for rows in self.proof.values() for got in (rows.get("model"), *(one.get("model") for one in reversed(rows.get("_kept", [])))))]
        found = next((got["path"] for got in rows if got and got["id"] == chosen), None)
        if found is None and chosen != usual.stem:
            raise geo.Refused("not-calibrated", what=["vision.model"])
        return found or str(usual)

    # ---- 核對與寫入 ----
    def verify(self):
        """進度裡的數字是不是後端真的量過、算過的。回傳對不上的項目。"""
        wrong, cameras = [], {one: self.part("camera", one) for one in geo.CAMERAS}
        for one, (own, old) in cameras.items():
            mark = digest(own.get("model"))
            if not old and not (own and self.proven_any(f"camera.{one}", lambda got: got["model"] == mark)):
                wrong.append(f"camera.{one}")
        if not self.data("camera").get("lanes") and not any(old for _own, old in cameras.values()):
            wrong.append("camera.lanes")  # 沒量四道，只剩圖面上的
        for arm in geo.ARMS:
            own, old = self.part("arm", arm)
            if old:
                continue
            if not own:
                wrong.append(f"arm.{arm}")
                continue
            judged = geo.judge_arm(own.get("points") or [])
            for p in own.get("points") or []:
                if not self.proven_any(f"aim.{arm}.fit.{p['id']}", lambda got: close(got["here"][:2], p["arm"], 0.3) and close(got["world"], p["world"], 0.01)):
                    wrong.append(f"arm.{arm}.fit.{p['id']}")
            if not judged["pass"]:
                wrong.append(f"arm.{arm}.points")
            for one in geo.CHECK_IDS:
                error = next((c["error"] for c in own.get("checks") or [] if c["id"] == one), None)
                if error is None or error > geo.ARM_CHECK or not self.proven_any(f"aim.{arm}.check.{one}", lambda got: abs(math.dist(got["here"][:2], got["want"]) - error) <= 0.3):
                    wrong.append(f"arm.{arm}.check.{one}")
            heights = own.get("heights") or {}
            for lane in (one for one in geo.LANES if geo.LANE_ARM[one] == arm):
                if lane not in heights or not self.proven_any(f"aim.{arm}.height.{lane}", lambda got: abs(got["here"][2] - heights[lane]) <= 0.2):
                    wrong.append(f"arm.{arm}.height.{lane}")
            if heights and max(heights.values()) - min(heights.values()) > geo.HEIGHT_GAP:
                wrong.append(f"arm.{arm}.height")
            for product in geo.PRODUCTS:
                at = ((own.get("bins") or {}).get(product) or {}).get("arm")
                if not at or not self.proven_any(f"aim.{arm}.bin.{product}", lambda got: close(got["here"][:2], at, 0.5)):
                    wrong.append(f"arm.{arm}.bin.{product}")
        return wrong

    def usable(self, *arms):
        """靜態夾取、量時間只要這支手臂的校正齊了。"""
        for arm in arms:
            part = self.arm_part(arm)
            if not part["matrix"] or part["pickX"] is None or not part["heights"] or len(part["heights"]) < 2 or not part["bins"] or len(part["bins"]) < 2:
                raise geo.Refused("not-calibrated")

    def draft(self, belt=None, lead=None, arms=geo.ARMS):
        """照這一組現在的校正組出設定，不寫檔。Y 用這一組自己的起點。"""
        self.usable(*arms)
        shift, template = self.shift(), read_json(self.group_file("config.json") or self.original / "config.json")
        lanes = {lane: (y0 - shift, y1 - shift) for lane, (y0, y1) in self.lanes().items()}
        parts = {}
        for arm in arms:
            part = self.arm_part(arm)
            a, b = part["matrix"]
            parts[arm] = {**part, "matrix": [[a[0], a[1], a[2] + a[1] * shift], [b[0], b[1], b[2] + b[1] * shift]]}
        timing = self.data("timing")
        belt = belt or (timing.get("belt") or {}).get("speed") or template["belt"]["speed_mm_s"]
        config = self.fill(template, lanes, parts, belt, lead or {"right": 1.0, "left": 1.0}, self.model())
        config["camera"]["homography_file"], config["camera"]["device_id"] = str(self.root / "groups" / self.group / "cameras.json"), CAMERA_ID["main"]
        self.apply_tune(config, arms)
        self.apply_conf(config)
        walked = self.proven("walked")
        for arm in arms:
            config["arms"][arm]["stage1_dry_verified"] = bool(walked and walked.get(arm) == self.path_mark(config, arm))
        return config

    # ---- 運轉設定：速度、高度、最小半徑、同時到先吸哪一道 ----
    # ---- 辨識的信心值（第 6 關「試看」調的）----
    def conf(self):
        """現在會用的：調過的，沒調過就是設定檔裡的。item 物品、eraser／tape 各自的瑕疵。"""
        vision = self.before()["vision"]
        by = vision.get("defect_conf_by_product") or {}
        base = {"item": vision["product_threshold"], **{name: by.get(geo.CLASS_OF[name], vision["conf_threshold"]) for name in CONF if name != "item"}}
        own = (self.proof.get("original", {}).get("conf") if self.group == "original" else self.proven("conf")) or {}
        return {**base, **own}

    def set_conf(self, values):
        if not isinstance(values, dict) or set(values) != set(CONF):
            raise geo.Refused("bad-request")
        clean = {name: round(geo.inside(CONF_WORD[name], values[name], CONF[name], ""), 2) for name in CONF}
        self.prove("conf", clean)
        return clean

    def apply_conf(self, config):
        """和 apply_tune 一樣：只換真的不一樣的欄位。"""
        conf, vision = self.conf(), config["vision"]
        if abs(vision["product_threshold"] - conf["item"]) > 1e-9:
            vision["product_threshold"] = conf["item"]
        by = vision.setdefault("defect_conf_by_product", {})
        for name in CONF:
            if name != "item" and abs(by.get(geo.CLASS_OF[name], vision["conf_threshold"]) - conf[name]) > 1e-9:
                by[geo.CLASS_OF[name]] = conf[name]

    def _tuned(self):
        """人調過的值。「原本」那組只看它自己的；其他組重做時沿用上一組調的。"""
        return (self.proof.get("original", {}).get("tune") if self.group == "original" else self.proven("tune")) or {}

    def tune(self):
        """現在會用的值：調過的，沒調過就是設定檔裡的。"""
        base, own = self.before(), self._tuned()
        arms = {}
        for arm in geo.ARMS:
            row = base["arms"][arm]
            high = row["heights_above_belt_mm"]
            arms[arm] = {"travel": row["travel_speed_mm_min"] / 60, "down": row["descend_speed_mm_min"] / 60, "hover": high["hover"], "safe": high["safe"],
                         "radius": row.get("min_reach_radius_mm", 137), **((own.get("arms") or {}).get(arm) or {})}
        first = {arm: min((row for row in base["lanes"] if row["arm"] == arm), key=lambda row: row["priority"])["id"] for arm in geo.ARMS}
        return {"arms": arms, "first": {**first, **(own.get("first") or {})}}

    def set_tune(self, arms, first):
        clean = {"arms": {}, "first": {}}
        for arm in geo.ARMS:
            row = (arms or {}).get(arm) or {}
            clean["arms"][arm] = {key: round(geo.inside(WORD[key], row.get(key), limit, "mm/秒" if key in ("travel", "down") else "mm"), 1) for key, limit in TUNE.items()}
            release = self.before()["arms"][arm]["heights_above_belt_mm"]["release"]
            if clean["arms"][arm]["safe"] < release:  # 08 的規定：放開不能比搬運高，不然啟動時才會被退回
                raise geo.Refused("out-of-range", name="搬運高度", side="min", limit=release, unit="mm")
            if clean["arms"][arm]["safe"] < clean["arms"][arm]["hover"] + 30:  # 搬運要比等待高一截，才越得過物品
                raise geo.Refused("out-of-range", name="搬運高度", side="min", limit=clean["arms"][arm]["hover"] + 30, unit="mm")
            lane = (first or {}).get(arm)
            if geo.LANE_ARM.get(lane) != arm:
                raise geo.Refused("bad-request")
            clean["first"][arm] = lane
        self.prove("tune", clean)
        return clean

    def apply_tune(self, config, arms):
        """只換真的不一樣的欄位；一樣的連寫法都不動，設定檔才不會無故被當成改過。"""
        tune = self.tune()

        def put(row, key, value):
            if row.get(key) != value:
                row[key] = value

        for arm in arms:
            row, own = config["arms"][arm], tune["arms"][arm]
            put(row, "travel_speed_mm_min", int(round(own["travel"] * 60)))
            put(row, "descend_speed_mm_min", int(round(own["down"] * 60)))
            put(row["heights_above_belt_mm"], "hover", own["hover"])
            put(row["heights_above_belt_mm"], "safe", own["safe"])
            put(row, "min_reach_radius_mm", own["radius"])
        for row in config["lanes"]:
            if row["arm"] in arms:
                put(row, "priority", 0 if tune["first"][row["arm"]] == row["id"] else 1)

    @staticmethod
    def path_mark(config, arm):
        """空跑走過的路線：點位、高度有變就要重走。"""
        row = {k: v for k, v in config["arms"][arm].items() if not k.startswith("_") and k not in ("stage1_dry_verified", "enabled", "port")}
        # 先吸哪一道也是手臂等待的地方，換了路線就不一樣
        return digest([row, min((one for one in config["lanes"] if one["arm"] == arm), key=lambda one: one["priority"])["id"]])

    def cameras(self):
        """這一組三台鏡頭的換算，寫成 08 讀的格式。"""
        import numpy as np
        saved, shift = copy.deepcopy(read_json(self.original / "cameras.json")), self.shift()
        for camera in geo.CAMERAS:
            model = self.part("camera", camera)[0].get("model")
            if model or shift != self.rail:
                matrix = self._raw_matrix(model) if model else self._old_camera(camera, shift)
                if model and shift:  # 自己量的從鐵邊量；這一組的 Y＝0 在綠帶邊，要跟四道、手臂用同一個起點
                    matrix = (np.array([[1, 0, 0], [0, 1, -shift], [0, 0, 1]]) @ np.array(matrix)).tolist()
                saved["devices"][CAMERA_ID[camera]] = {"device_id": CAMERA_ID[camera], "frame_size": list(geo.FRAME), "homography": matrix}
        return saved

    def before(self):
        """現在設定檔裡的內容：這一組寫過就用它，沒有就是原本那組。"""
        return read_json(self.group_file("config.json") or self.original / "config.json")

    def changes(self, config):
        """要寫進去的欄位，一行一個：{field, from, to}。"""
        mine = self.group_file("cameras.json")
        return self.differences(self.before(), config, read_json(mine or self.original / "cameras.json"), self.cameras(), "這一組的換算")

    @staticmethod
    def differences(old, config, then, now, word):
        rows = []

        def walk(a, b, path):
            if isinstance(a, dict) and isinstance(b, dict):
                for key in b:
                    if not key.startswith("_"):
                        walk(a.get(key), b[key], [*path, key])
            elif isinstance(b, list) and b and isinstance(b[0], dict):
                before = {one["id"]: one for one in a or []}
                for one in b:
                    walk(before.get(one["id"]), one, [*path, one["id"]])
            elif a != b:
                rows.append({"field": ".".join(path), "from": a, "to": b})

        walk(old, config, [])
        for camera in geo.CAMERAS:
            if (then["devices"].get(CAMERA_ID[camera]) or {}).get("homography") != now["devices"][CAMERA_ID[camera]]["homography"]:
                rows.append({"field": f"cameras.{camera}.homography", "from": "現在的換算", "to": word})
        return rows

    def token(self, config):
        return digest([self.group, config, self.cameras()])[:24]

    def write(self, config, token):
        """使用者看過欄位、按了確認（token 相符）才寫。原本那組只記下「這次運轉用這些值」，檔案不動。"""
        with self.lock:
            if token != self.token(config):
                raise geo.Refused("config-confirm")
            if self.group == "original":
                self.prove("confirmed", token)
                return
            folder = self.root / "groups" / self.group
            self._keep(folder)
            mine = self.proof.get(self.group, {})
            proof = {**self.proof, self.group: {**mine, "confirmed": token}}
            # 設定是從這些量測結果算出來的；一起留著，還原時才能整套回來
            stages = {"stages": {stage: self.row(stage) for stage in STAGES[1:]}, "proof": mine}
            here = f"groups/{self.group}/"
            self._commit({here + "cameras.json": self.cameras(), here + "config.json": config, here + "stages.json": stages, "proof.json": proof})
            self.proof = proof

    @staticmethod
    def _keep(folder):
        """把現在這份收進紀錄。"""
        if not (folder / "config.json").exists():
            return
        name, count = time.strftime("%Y%m%d-%H%M%S"), 0
        while (folder / "history" / f"{name}-{count:02d}").exists():
            count += 1
        keep = folder / "history" / f"{name}-{count:02d}"
        keep.mkdir(parents=True)
        for one in SAVED:
            if (folder / one).exists():
                shutil.copyfile(folder / one, keep / one)

    def last_kept(self):
        """上一份和現在不一樣的設定：(資料夾, 會變的欄位)。"""
        if self.group == "original":
            raise geo.Refused("read-only")
        folder = self.root / "groups" / self.group
        if (folder / "config.json").exists():
            now, cameras = read_json(folder / "config.json"), read_json(folder / "cameras.json")
            measured = (read_json(folder / "stages.json") or {}).get("stages") or {}
            for old in sorted((folder / "history").glob("*"), reverse=True):
                then, lens, back = (read_json(old / one) for one in SAVED)
                if not (then and lens and back):  # 少一個檔就不是完整的一份，不能拿來還原
                    continue
                rows = self.differences(now, then, cameras, lens, "上一份的換算")
                rows = [one for one in rows if one["field"] != "camera.homography_file"]  # 只是檔案放在哪，不是設定
                if rows:  # 量測紀錄也會一起換回去，要讓人看到
                    data = lambda stages, stage: (stages.get(stage) or {}).get("data")
                    rows += [{"field": f"stages.{stage}", "from": "現在量的", "to": "上一份量的"} for stage in STAGES[1:] if data(measured, stage) != data(back.get("stages") or {}, stage)]
                    return old, rows
        raise geo.Refused("no-history")

    def restore(self, token):
        """回到上一份設定，量測結果也一起回來。現在這份收進紀錄，再按一次就換回來。"""
        with self.lock:
            source, rows = self.last_kept()
            if token != digest([source.name, rows])[:24]:
                raise geo.Refused("config-confirm")
            folder = self.root / "groups" / self.group
            saved = {one: read_json(source / one) for one in SAVED}
            self._keep(folder)
            back = saved["stages.json"]
            mine = back["proof"] if isinstance(back.get("proof"), dict) else self.proof.get(self.group, {})
            proof = {**self.proof, self.group: {**mine, "confirmed": None}}
            # 畫面的進度也一起換：不然中途停電，會是舊的設定配新的量測
            stages = {"connect": self.row("connect"), **(back.get("stages") or {})}
            if (stages.get("dynamic") or {}).get("status") == "passed":
                stages["dynamic"] = {**stages["dynamic"], "status": "recheck", "steps": {}}
            progress = {**self.progress, "stages": stages, "groups": [{**one, "verified": False} if one.get("id") == self.group else one for one in self.progress["groups"]]}
            self._commit({**{f"groups/{self.group}/{one}": data for one, data in saved.items()}, "proof.json": proof, "progress.json": progress})
            self.proof, self.progress = proof, progress
            return source.name, back.get("stages")
