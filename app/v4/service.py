"""八關每一個動作的後端。約定見 web/src/data/contract.js；規則：
  - 手臂一次只做一件事。正在動、正在運轉、沒有確認、超出範圍，一律退回，手臂完全不動
  - 失敗回 {ok: false, failures: [...]}，不會讓後端結束
"""

import contextlib
import filecmp
import math
import os
import re
import secrets
import statistics
import threading
import time
from pathlib import Path

import dynamic
import dynamic_core
import eyes
import geo
import simworld
import store as files
from arms import ArmError, ArmLink

CHECKS = ("program", "camera", "people", "estop")
SAFE = 100.0  # 橫移時離皮帶多高
TIMED = {"right": "L3", "left": "L2"}
def model_name(name):
    """使用者的檔名 → 能當檔名的名字，不含資料夾和副檔名。"""
    stem = re.sub(r"\.pt$", "", re.split(r"[\\/]", str(name))[-1], flags=re.I)
    stem = re.sub(r'[<>:"|?*\x00-\x1f]', "", stem).strip(" .")[:60].strip(" .")
    return f"模型 {stem}".strip() if not stem or re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem) else stem


LEAD_RANGE = (0.2, 6.0)  # 提前量，秒
SIDE_RANGE = (-10.0, 10.0)  # 左右微調，mm
EXTRA_RANGE = (-1.0, 1.0)  # 雙道的第 4 道多提前，秒
BELT_RANGE = (5, 50)  # mm/s。吸盤要跟著皮帶走，而手臂貼著皮帶最快 50
PAPER_STEP = 1.0  # 手還拿著紙條時，一步最多幾 mm
GRAB = 14.0  # 模擬：吸盤離物品中心這麼近才吸得到


class Cancelled(Exception):
    pass


def refuse(device, code, **extra):
    return {"ok": False, "failures": [{"device": device, "code": code, **extra}]}


class Service:
    def __init__(self, root, real=False):
        geo.TOOL = geo.CONTROLLER if real else geo.CUP
        self.real, self.store = real, files.Store(root, real)
        self.lock = threading.RLock()
        self.news = threading.Condition()
        self.version = 0
        self.session = time.strftime("%Y-%m-%d") + "#" + secrets.token_hex(4)
        self.claimed, self.task, self.busy, self.run = False, None, None, None
        self.models_lock = threading.RLock()
        self.starting = None  # 正在載入辨識、手臂還沒開始動的那次運轉
        self.asking = threading.local()  # 這個動作是哪一頁送來的
        self.eye_sign, self._framed = None, (None, None)
        self.item, self.watch, self.paper = None, None, {}
        self.turn = 0  # 重做第 1 關、斷線後，之前還沒做完的一律作廢
        self.shots, self.models, self.aim = {}, None, None  # shots：{代號: (轉正後的影像, 當時轉幾度)}
        self.page = files.read_json(self.store.root / "page.json")  # 正在操作的那一個網頁；後端重開也記得
        self.cameras_state = {camera: "idle" for camera in geo.CAMERAS}
        self.detector, self.eye, self.eye_used = eyes.Detector(), None, 0.0
        self.try_count, self.try_placed = 0, 0.0
        self.eye_news, self.eye_seen = threading.Condition(), []
        self.runs = self.store.root / "runs"
        self.last_show, self.show_run, self.eye_tracks = None, None, {}
        self.world, self.painter = None, None
        self.faults = set()
        if real:
            import serial
            self.cameras = eyes.RealCameras(self.store.wiring()["cameras"])

            def open_port(name):
                port = serial.Serial(baudrate=115200, stopbits=1, timeout=0.1, write_timeout=2)
                port.port = name
                return port
        else:
            self.runs.mkdir(parents=True, exist_ok=True)
            self.world = simworld.World(str(self.store.root / "world.json"))
            self.world.flush()
            self.painter = simworld.Painter(str(Path(__file__).parent / "assets"))
            self.cameras = eyes.SimCameras(self.world, self.painter, self.store.wiring()["cameras"], files.CAMERA_ID)
            open_port = lambda name: simworld.SimSerial(self.world, name)
        ports = self.store.wiring()["ports"]
        self.found, self.found_shots = None, {}  # 認設備時列出來的
        self.links = {arm: ArmLink(arm, ports[arm], open_port, self.tell) for arm in geo.ARMS}
        newest = max((p for p in self.runs.glob("*/show.json")), key=lambda p: p.stat().st_mtime, default=None) if self.runs.exists() else None
        if newest:
            self.last_show = dynamic.closed_run(newest.parent)
        self.alive = True
        threading.Thread(target=self._pulse, daemon=True).start()

    # ---- 狀態 ----
    def tell(self):
        with self.news:
            self.version += 1
            self.news.notify_all()

    def state(self):
        run = self.run
        arms = {}
        for arm, link in self.links.items():
            arms[arm] = link.view()
        return {"frames": self.frames(), "session": self.session, "claimed": self.claimed, "task": self.task, "item": self.item, "watch": self.watch, "paper": self.paper,
                "page": self.page, "turns": {camera: self.store.turn(camera) for camera in geo.CAMERAS},
                "dynamic": run and {"mode": run.mode, "ending": run.ending, "run": run.id},
                "cameras": {camera: {"state": state, "live": self._awake(camera)} for camera, state in self.cameras_state.items()}, "arms": arms, "version": self.version, **({"sim": self._sim_view()} if self.world else {})}

    def _awake(self, camera):
        """這一台的畫面現在是活的，還是停在最後一張。"""
        if camera == "main" and (self.run or self.eye):
            return True
        return self.cameras.awake(camera)

    def frames(self):
        """手動「座標」的換算，校正或現場設定變了才重算。"""
        store = self.store
        if self._framed[0] is None or self._framed[0][0] is not store.progress or self._framed[0][1] is not store.site:
            self._framed = ((store.progress, store.site), store.frames())
        return self._framed[1]

    def _sim_view(self):
        """模擬面板與第 4 關的觸感。"""
        feel = {}
        for arm, link in self.links.items():
            if link.xyz:
                z = link.xyz["z"] - (7 if f"height.{arm}" in self.faults else 0)
                feel[arm] = {lane: self.world.feel(arm, lane, z) for lane in geo.LANES if geo.LANE_ARM[lane] == arm}
        faults = set(self.faults) | {f"camera.{one}" for one in self.world.missing_cameras}
        for arm, one in self.world.arms.items():
            faults |= {f"link.{arm}"} if not one.plugged else set()
            faults |= {f"{one.fault}.{arm}"} if one.fault in ("home", "move") else set()
        if self.world.sense:
            faults.add(f"sense.{self.world.sense}")
        return {"faults": sorted(faults), "feel": feel}

    def wait_state(self, since, limit=20.0):
        with self.news:
            self.news.wait_for(lambda: self.version != since, limit)
        return self.state()

    def put(self, **values):
        for key, value in values.items():
            setattr(self, key, value)
        self.tell()

    def _pulse(self):
        """閒著時看手臂的線還在不在；模擬時順便放料。"""
        last = 0.0
        while self.alive:
            time.sleep(0.1)
            try:  # 這條停了就沒人看斷線，所以出什麼錯都要繼續
                if self.world:
                    self.world.tick()
                if time.time() - last > 1.5:
                    last = time.time()
                    if self.run is None:
                        for link in self.links.values():
                            link.beat()
                    if self.eye and not self.busy and time.time() - self.eye_used > 90:
                        with self.doing("server"):  # 真鏡頭重開要幾秒，這段時間別人先等
                            self.close_eye()
            except (geo.Refused, Cancelled):
                pass
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()

    # ---- 共同的關卡 ----
    @contextlib.contextmanager
    def doing(self, device, task=None, arm=None, confirmed=None, cameras=()):
        """一次只有一件事；第二個送進來的直接退回，不排隊。"""
        with self.lock:
            page = getattr(self.asking, "page", None)
            if page is not None and self.stale(page):  # 排隊的時候，別的頁面接手了
                raise geo.Refused("old-page", device="server")
            if self.run is not None:
                raise geo.Refused("dynamic")
            if self.busy:
                raise geo.Refused("busy")
            if not self.claimed:
                raise geo.Refused("not-ready")
            if arm is not None:
                link = self.links.get(arm)
                if link is None or link.link != "on" or link.home != "yes":
                    raise geo.Refused("not-ready")
                if confirmed is not True:
                    raise geo.Refused("not-confirmed")
            if any(self.cameras_state.get(one) != "ok" for one in cameras):
                raise geo.Refused("not-ready")
            self.busy, mine = device, self.turn
        try:
            if task:
                self.put(task=task)
            try:
                yield mine
            except (geo.Refused, ArmError):
                if mine != self.turn:  # 被「解除連線」打斷的，不是設備壞掉
                    raise Cancelled from None
                raise
            if mine != self.turn:
                raise Cancelled
        finally:
            with self.lock:
                self.busy = None
                if task:
                    self.put(task=None)

    def take_page(self, page):
        """工作台打開（或重新整理）：由這一頁操作，之前開著的那一頁就不能再下指令。"""
        with self.lock:
            if page and page != self.page:
                self.page = str(page)[:60]
                files.write_json(self.store.root / "page.json", self.page)
        self.tell()

    def stale(self, page, name=None):
        """是不是舊的那一頁送來的。舊頁的進度比較舊，照它做會用錯校正；只有「結束」一定收。"""
        return page != self.page and self.page is not None and name not in ("endDynamic", "release") and not str(name).startswith("sim.")

    def call(self, name, args, page=None):
        """網頁送來的每個動作都走這裡。"""
        self.asking.page = page
        action = ACTIONS.get(name) or (None if self.real else SIM_ACTIONS.get(name))
        if action is None:
            return refuse("server", "unknown")
        arm = args.get("arm") if isinstance(args, dict) else None
        device = f"arm.{arm}" if arm in geo.ARMS and name not in ("findItem",) else "camera." + args["camera"] if args.get("camera") in geo.CAMERAS else "server"
        try:
            return action(self, **args) or {"ok": True}
        except Cancelled:
            return {"ok": False, "cancelled": True, "failures": []}
        except geo.Refused as no:
            extra = dict(no.extra)
            return refuse(extra.pop("device", device), no.code, **extra)
        except ArmError as error:
            print(f"[手臂] {name} {device} {error.code} {error.detail}", flush=True)
            return refuse(device if device.startswith("arm.") else "server", error.code)
        except TypeError as error:  # 少了或多了欄位
            print(f"[請求] {name} {error!r}", flush=True)
            return refuse("server", "bad-request")
        except OSError as error:
            print(f"[存檔] {name} {error!r}", flush=True)
            return refuse("server", "disk")
        except Exception as error:  # noqa: BLE001 - 任何意外都不能讓後端結束
            import traceback
            traceback.print_exc()
            return refuse("server", "failed", detail=repr(error))

    def call_progress(self, progress):
        try:
            self.store.save_progress(progress)
            return {"ok": True}
        except geo.Refused as no:
            return refuse("server", no.code)
        except OSError as error:  # 磁碟滿、檔案被鎖：沒存成就說沒存成
            print(f"[存檔] 進度 {error!r}", flush=True)
            return refuse("server", "disk")

    # ---- 連線 ----
    def claim(self, checks=None):
        if not isinstance(checks, dict) or not all(checks.get(one) is True for one in CHECKS):
            raise geo.Refused("not-confirmed")
        self.put(claimed=True)

    def scan_cameras(self):
        failures = []
        with self.doing("server"):
            for link in self.links.values():
                link.disconnect()
            self.close_eye()
            self.cameras_state = {camera: "busy" for camera in geo.CAMERAS}
            self.tell()
            self.cameras.refresh()
            for camera in geo.CAMERAS:
                ok = self.cameras.scan(camera)
                self.cameras_state[camera] = "ok" if ok else "fail"
                self.tell()
                if not ok:
                    failures.append({"device": f"camera.{camera}", "code": "camera-missing"})
            self.cameras.view("main")
        return {"ok": False, "failures": failures} if failures else None

    def connect_arms(self, ids=geo.ARMS):
        self.need_claim()
        self.known(ids)
        failures = []
        with self.doing("server"):
            for arm in (one for one in geo.ARMS if one in ids):
                try:
                    self.links[arm].connect()
                except ArmError as error:
                    failures.append({"device": f"arm.{arm}", "code": error.code})
        return {"ok": False, "failures": failures} if failures else None

    def _ports(self):
        if self.world:
            return [{"name": name, "word": "模擬序列埠"} for arm, name in sorted(simworld.PORT_OF.items(), key=lambda row: row[1]) if self.world.arms[arm].plugged]
        from serial.tools import list_ports
        return [{"name": one.device, "word": one.description or ""} for one in sorted(list_ports.comports(), key=lambda one: one.device)]

    def list_devices(self):
        """認設備：先全部斷開，再列出這台電腦找得到的鏡頭（各拍一張）和序列埠。"""
        with self.lock:
            if self.run is not None:
                raise geo.Refused("dynamic")
            if self.busy:
                raise geo.Refused("busy")
            self.busy = "server"
        try:
            self.release()
            self.put(task="devices")
            cameras, self.found_shots = [], {}
            for key, name in self.cameras.listing():
                frame = self.cameras.shot(key)
                if frame is not None:
                    self.found_shots[key] = eyes.jpeg(frame[::3, ::3], 72)
                cameras.append({"id": key, "name": name, "picture": frame is not None})
            ports = self._ports()
            self.found = {"cameras": [one["id"] for one in cameras], "ports": [one["name"] for one in ports]}
            return {"ok": True, "cameras": cameras, "ports": ports, "now": self.store.wiring()}
        finally:
            with self.lock:
                self.busy = None
            self.put(task=None)

    def set_devices(self, cameras=None, ports=None):
        """記下哪個位置用哪一台。只能在斷開的時候改；改完從第 1 關再連一次。"""
        with self.lock:
            if self.run is not None or self.busy or self.claimed:
                raise geo.Refused("busy")
        if self.found is None:
            raise geo.Refused("bad-request")
        now = self.store.wiring()
        new = {"cameras": dict(now["cameras"]), "ports": dict(now["ports"])}
        for kind, picked, roles in (("cameras", cameras, geo.CAMERAS), ("ports", ports, geo.ARMS)):
            if picked is None:
                continue
            if not isinstance(picked, dict) or set(picked) != set(roles) or len(set(picked.values())) != len(roles) or any(one not in self.found[kind] for one in picked.values()):
                raise geo.Refused("bad-request")
            new[kind] = {role: picked[role] for role in roles}
        changed = {kind: new[kind] != now[kind] for kind in new}
        self.store.set_wiring(new)
        self.cameras.ids = dict(new["cameras"])
        for arm in geo.ARMS:
            self.links[arm].port_name = new["ports"][arm]
        self.tell()
        return {"ok": True, "changed": changed, "now": new}

    def need_claim(self):
        """現場四項沒有逐項確認過，手臂連接都不接。"""
        if not self.claimed:
            raise geo.Refused("not-confirmed")

    @staticmethod
    def known(ids):
        if not isinstance(ids, (list, tuple)) or not ids or any(one not in geo.ARMS for one in ids):
            raise geo.Refused("bad-request")

    def steady(self, *arms):
        """自動走位前：停著、沒報警、吸盤朝下。歪著走直線，會一路歪到皮帶上。"""
        for arm in arms:
            link = self.links[arm]
            seen = link.must_ask()
            if seen["alarm"]:
                link.fail("move-failed", "手臂報警")
            if seen["mode"] != "idle":
                raise geo.Refused("busy", device=f"arm.{arm}")
            if any(abs(turn) > 0.5 for turn in seen["spin"]):
                raise geo.Refused("tilted", device=f"arm.{arm}")

    def home_arms(self, ids=geo.ARMS, confirmed=None):
        self.need_claim()
        self.known(ids)
        if confirmed is not True:
            raise geo.Refused("not-confirmed")
        with self.doing("server"):
            for arm in (one for one in geo.ARMS if one in ids):  # 右先左後，不同時動
                if self.links[arm].link != "on":
                    raise geo.Refused("not-ready", device=f"arm.{arm}")
                try:
                    if self.links[arm].stuck:
                        self.links[arm].connect()
                    self.links[arm].go_home()
                except ArmError as error:  # 一支沒回到，另一支就不要再動
                    raise geo.Refused(error.code, device=f"arm.{arm}") from None

    def ready(self):
        return self.claimed and all(one == "ok" for one in self.cameras_state.values()) and all(link.link == "on" and link.home == "yes" for link in self.links.values())

    def verify_connection(self):
        with self.doing("server"):
            for camera in geo.CAMERAS:
                if self.cameras_state[camera] != "ok" or (self.cameras.awake(camera) and self.frame(camera) is None):  # 沒開著的，連線時試開過了
                    self.cameras_state[camera] = "fail"
                    raise geo.Refused("camera-missing", device=f"camera.{camera}")
            for arm, link in self.links.items():
                if link.link != "on" or link.home != "yes":
                    raise geo.Refused("not-ready", device=f"arm.{arm}")
                link.must_ask()

    def quick_check(self, stage=None):
        self.verify_connection()

    def release(self):
        with self.lock:
            if self.run is not None:
                raise geo.Refused("dynamic")
            self.turn += 1
        for link in self.links.values():
            link.halt()  # 正在走的那一段收不回來，但後面的、另一支手臂的都不送了
        self.close_eye()
        for link in self.links.values():
            link.disconnect()
        self.cameras.close()
        self.cameras_state = {camera: "idle" for camera in geo.CAMERAS}
        self.put(claimed=False, task=None, item=None, watch=None, paper={})

    def frame(self, camera):
        """現在的畫面，已經轉正。"""
        if self.cameras_state.get(camera) not in ("ok", "busy"):
            return None
        return eyes.upright(self.cameras.grab(camera), self.store.turn(camera))

    def picture(self, camera, wide=0, lines=False):
        """小畫面、放大看用的 JPEG。lines：沒在辨識時也畫出四道（展示網用）。"""
        user = self.run.vision if self.run else self.eye
        if camera == "main" and user and user.alive:
            return eyes.turn_jpeg(user.live(), self.store.turn("main"))
        if self.run or self.cameras_state.get(camera) != "ok":
            return None
        frame = self.cameras.latest(camera)  # 只是看：拿最新的一張，不用等下一張
        if frame is None:
            return None
        matrix = self.store.camera_matrix("main", raw=True) if lines and camera == "main" else None
        if matrix is not None:
            frame = eyes.lane_lines(frame, matrix, self.store.lanes())
        return eyes.jpeg(eyes.upright(eyes.smaller(frame, wide), self.store.turn(camera)), 78)

    def point_at(self, camera, x, y):
        """畫面上這一點（0～1，轉正後的畫面）在皮帶上是哪裡。只是換算，不動任何設備。"""
        if camera not in geo.CAMERAS:
            raise geo.Refused("bad-request")
        x, y = geo.inside("x", x, (0, 1), ""), geo.inside("y", y, (0, 1), "")
        matrix = self.store.camera_matrix(camera)
        if matrix is None:
            raise geo.Refused("not-calibrated", device=f"camera.{camera}")
        wide, high = geo.FRAME if self.store.turn(camera) in (0, 180) else geo.FRAME[::-1]
        wx, wy = geo.to_world(matrix, (x * (wide - 1), y * (high - 1)))
        lane = next((name for name, (low, top) in self.store.lanes().items() if low <= wy < top), None)
        return {"ok": True, "x": round(wx, 1), "y": round(wy - self.store.shift(), 1), "lane": lane}

    def turn_camera(self, camera, turn):
        """這台鏡頭的畫面要轉幾度才是正的。存在這個現場的設定；量過的換算會自動跟著換。"""
        if camera not in geo.CAMERAS or turn not in geo.TURNS:
            raise geo.Refused("bad-request")
        with self.lock:
            if self.run is not None or self.busy:
                raise geo.Refused("busy")
            self.shots = {}  # 舊的定格是舊的方向，不能再拿來標點
            self.store.set_turn(camera, turn)
        self.tell()

    def view_camera(self, camera):
        if self.cameras_state.get(camera) != "ok":
            raise geo.Refused("not-ready", device=f"camera.{camera}")
        if (self.run or self.starting) and camera != "main":
            raise geo.Refused("dynamic", device=f"camera.{camera}")
        if self.run or self.starting or (camera == "main" and self.eye) or self.cameras.awake(camera):
            return
        if not self.cameras.view(camera) and not self.run and not (camera == "main" and self.eye):
            if camera == "main" and self.busy:  # 正要借給辨識程式
                return
            self.cameras_state[camera] = "fail"
            self.tell()
            raise geo.Refused("camera-missing", device=f"camera.{camera}")
        self.tell()

    def camera_window(self):
        """運轉、試看時，把主鏡頭畫面另開成桌面視窗。關掉視窗不影響運轉。"""
        user = self.run.vision if self.run else self.eye
        if not user or not user.alive:
            raise geo.Refused("not-ready", device="camera.main")
        user.window()

    # ---- 手臂能去哪裡 ----
    def box(self, arm, zone=None):
        if zone not in ("belt", "bin"):
            return geo.LIMITS[arm]
        box = dict(geo.SIM_ZONES[zone])
        if self.real and zone == "belt":  # 真的手臂，皮帶面不在 Z＝0；底線看量過的
            lowest = min(one["z"] for one in self.frames()[arm]["lanes"])
            box["z"] = (lowest - 3 - self.store.lower, box["z"][1])
        if self.real and zone == "bin":
            top = max(one["z"] for one in self.frames()[arm]["lanes"])
            box["z"] = (top + 60, box["z"][1])
        return box

    def allow(self, arm, xyz, zone=None):
        """直線走到這裡可不可以。"""
        geo.check_box(xyz, self.box(arm, zone))
        if not geo.reachable(geo.move_tip(self.links[arm].pose, xyz["x"], xyz["y"], xyz["z"])):
            raise geo.Refused("unreachable")

    def allow_down(self, arm, x, y, z, zone):
        geo.check_box({"x": x, "y": y, "z": z}, self.box(arm, zone))
        if math.hypot(x, y) < geo.MIN_REACH:
            raise geo.Refused("too-close")
        pose = geo.solve_down(x, y, z)
        if not geo.reachable(pose) or math.dist(tuple(geo.tip_of(pose).values()), (x, y, z)) > 0.5:
            raise geo.Refused("unreachable")

    def world_y(self, arm, x, y):
        """手臂座標在皮帶的哪個 Y。用這一組量好的換算，還沒量就用原本那組的。"""
        return geo.invert_affine(self.frames()[arm]["matrix"], (x, y))[1]

    def belt_z(self, arm, y):
        """離這個 Y 最近那一道的皮帶面，手臂座標的高度。"""
        return min(self.frames()[arm]["lanes"], key=lambda one: abs(one["y"] - y))["z"]

    def floor(self, arm, xyz, paper=False):
        """再低就會壓到皮帶的高度。墊紙條量高度時，皮帶可能比上次低，才准往下多探一點。"""
        y = self.world_y(arm, xyz["x"], xyz["y"])
        if not paper:
            return self.belt_z(arm, y) - 0.3
        if self.world:
            lane = min((one for one in geo.LANES if geo.LANE_ARM[one] == arm), key=lambda one: abs(sum(geo.LANES[one][1:]) / 2 - y))
            return simworld.CONTACT[lane] - 1.01
        return self.belt_z(arm, y) - 2.0 - self.store.lower

    def keep_off(self, arm, goal, before, paper=False):
        """在皮帶與鐵邊上方，不能低到壓下去；已經太低時只准往上。每一種手動都要過這一關。"""
        if -20 <= self.world_y(arm, goal["x"], goal["y"]) <= 380 and goal["z"] < self.floor(arm, goal, paper) and goal["z"] <= before["z"] + 1e-6:
            raise geo.Refused("touching")

    # ---- 手動 ----
    def _moved(self, arm, before):
        """記下對準到哪裡：之後寫設定前，拿這個核對畫面送來的數字。"""
        link = self.links[arm]
        if self.aim and self.aim["arm"] == arm:
            self.store.prove(self.aim["key"], {"world": self.aim["world"], "want": self.aim["want"], "here": [round(link.xyz[a], 3) for a in "xyz"]})
        return {"ok": True, "before": before, "after": dict(link.xyz)}

    def jog(self, arm, dir, step, speed, confirmed=None, zone=None, paper=False):
        """paper：人的手還拿著紙條量高度，只准上下、一步最多 1 mm。"""
        with self.doing(f"arm.{arm}", None, arm, confirmed):
            link = self.links[arm]
            geo.inside("速度", speed, geo.SPEED, "")
            geo.inside("步距", step, (geo.STEP[0], PAPER_STEP) if paper is True else geo.STEP, "mm")  # 方向只看 dir；負的步距會反過來走，不收
            if not re.fullmatch(r"[+-]Z" if paper is True else r"[+-][XYZ]", str(dir)):
                raise geo.Refused("bad-request")
            link.must_ask()  # 從現在真的位置算，不用上一次記的
            before = dict(link.xyz)
            goal = dict(before)
            goal[dir[1].lower()] += step if dir[0] == "+" else -step
            self.allow(arm, goal, zone)
            self.keep_off(arm, goal, before, paper is True)
            link.line_to(goal["x"], goal["y"], goal["z"], speed * 60, "手動")
            return self._moved(arm, before)

    def move_to(self, arm, xyz=None, speed=None, confirmed=None, world=None):
        """走到一個座標。world：{x, y 從鐵邊量, z 離皮帶多高}，用這一組的校正換算；xyz：手臂自己的座標。"""
        with self.doing(f"arm.{arm}", None, arm, confirmed):
            geo.inside("速度", speed, geo.SPEED, "")
            goal = {axis: geo.number(axis.upper(), (world or xyz or {}).get(axis)) for axis in "xyz"}
            if world:
                x, y = geo.apply_affine(self.frames()[arm]["matrix"], (goal["x"], goal["y"]))
                goal = {"x": x, "y": y, "z": self.belt_z(arm, goal["y"]) + goal["z"]}
            link = self.links[arm]
            link.must_ask()
            before = dict(link.xyz)
            self.allow(arm, goal)
            self.keep_off(arm, goal, before)
            self.aim = None
            if math.dist((before["x"], before["y"]), (goal["x"], goal["y"])) <= 1:
                link.line_to(goal["x"], goal["y"], goal["z"], speed * 60, "直達", there=True)
            else:  # 有橫著走：先升高、走過去、再降下，不從物品和鐵邊中間掃過去
                self.steady(arm)
                self.travel(arm, goal["x"], goal["y"], goal["z"], None, speed)
            return self._moved(arm, before)

    def _pose(self, arm, pose, speed):
        geo.inside("速度", speed, geo.SPEED, "")
        geo.check_pose(pose)
        low, before, start = geo.LIMITS[arm]["z"][0], dict(self.links[arm].xyz), self.links[arm].pose
        # 六軸一起轉，吸盤走的是弧線：不能只看終點，路上每一段都要夠高
        for part in range(1, 41):
            here = geo.tip_of([a + (b - a) * part / 40 for a, b in zip(start, pose)])
            geo.inside("Z", here["z"], (min(low, before["z"]) if part < 40 else low, math.inf), "mm")
            self.keep_off(arm, here, before)
        self.aim = None
        self.links[arm].joints_to(list(map(float, pose)), speed * 60, "六軸")
        return self._moved(arm, before)

    def move_pose(self, arm, pose, speed, confirmed=None):
        with self.doing(f"arm.{arm}", None, arm, confirmed):
            return self._pose(arm, pose, speed)

    def jog_joint(self, arm, joint, step, speed, confirmed=None):
        with self.doing(f"arm.{arm}", None, arm, confirmed):
            geo.inside("步距", abs(geo.number("步距", step)), geo.STEP, "°")  # 關節的正負就是方向
            if joint not in range(6) or isinstance(joint, bool):
                raise geo.Refused("bad-request")
            self.links[arm].must_ask()
            pose = list(self.links[arm].pose)
            pose[joint] += step
            return self._pose(arm, pose, speed)

    def suction(self, arm, action, confirmed=None):
        if action not in ("on", "off", "blow"):
            raise geo.Refused("bad-request")
        if action == "off":  # 停在半路、還沒回原點也要關得掉；手臂不會動
            self.known([arm])
            with self.doing(f"arm.{arm}", f"suction.{arm}"):
                if self.links[arm].link != "on":
                    raise geo.Refused("not-ready")
                self.links[arm].blow("off")
            return
        with self.doing(f"arm.{arm}", f"suction.{arm}", arm, confirmed):
            self.links[arm].blow(action)

    # ---- 第 3 關 ----
    def _crosses(self, camera):
        """這一組的十字位置：量到的綠帶從哪裡開始，十字就跟著移。"""
        edge = self.store.data("camera").get("edge") or {}
        near = edge.get("near") if edge.get("zero") == "inner" else None  # 舊的從外緣量的不採用，用預設
        return geo.crosses(camera, near if isinstance(near, (int, float)) and 0 < near < 100 else geo.GREEN)

    def _lay_paper(self, camera, group="camera", ids=None, odd=None):
        """模擬：把十字紙貼上去。人貼的本來就會差一點點。"""
        spots = {}
        for key, (x, y) in self._crosses(camera).items():
            dx, dy = odd.get(key, (0, 0)) if odd else (0, 0)
            spots[key] = (x + dx, y + dy)
            self.paper = {k: v for k, v in self.paper.items() if k != f"camera.{camera}.{key}"}
            if dx or dy:
                self.paper[f"camera.{camera}.{key}"] = [dx, dy]
        with self.world.lock:
            self.world.still, self.world.crosses = None, {camera: spots}

    def freeze_camera(self, camera):
        with self.doing(f"camera.{camera}", f"photo.{camera}", cameras=(camera,)):
            if camera == "main":
                self.close_eye()
            if self.world:
                self._lay_paper(camera, odd={"4": (7, 6) if camera == "main" else (16, 14)} if self.take(f"paper.{camera}") else None)
                if self.take(f"photo.{camera}"):
                    self.world.crosses = {}
                time.sleep(0.3)
            frame = self.frame(camera)
            if self.world:
                self.world.crosses = {}
            if frame is None:
                self.cameras_state[camera] = "fail"
                raise geo.Refused("camera-missing")
            turn = self.store.turn(camera)
            blank = self.world and not any(eyes.find_cross(frame, geo.retwist(geo.project(camera, *spot), geo.MOUNT[camera], turn)) for spot in self._crosses(camera).values())
            if float(frame.mean()) < 12 or blank:
                raise geo.Refused("no-cross")
            shot = f"{camera}-{secrets.token_hex(5)}"
            self.shots = {**dict(list(self.shots.items())[-5:]), shot: (frame, turn)}
            return {"ok": True, "shot": {"id": shot, "url": f"/api/v4/shots/{shot}.jpg", "size": list(geo.frame_size(turn))}}

    def _pixel(self, pixel):
        if not isinstance(pixel, (list, tuple)) or len(pixel) != 2:
            raise geo.Refused("bad-request")
        return [geo.number("畫面", v) for v in pixel]

    def refine_point(self, camera, shot, pixel):
        pixel, kept = self._pixel(pixel), self.shots.get(shot)
        if kept is None:
            raise geo.Refused("old-shot", device=f"camera.{camera}")
        found = eyes.find_cross(kept[0], pixel)
        return {"ok": True, "found": found is not None, "pixel": found or pixel}

    def _spots(self, camera, rows, ids):
        """點的編號、位置都要是約定好的十字；不收畫面自己編的座標。"""
        rows = rows or []
        if [one.get("id") for one in rows] != list(ids):
            raise geo.Refused("bad-request")
        spots = self._crosses(camera)
        for one in rows:  # 畫面說的位置和這裡不一樣：兩邊版本不同，算出來會整組偏掉
            told = one.get("world")
            if isinstance(told, (list, tuple)) and [round(float(v), 2) for v in told] != [round(float(v), 2) for v in spots[one["id"]]]:
                raise geo.Refused("old-page")
        return [{"id": one["id"], "pixel": self._pixel(one["pixel"]), "world": list(spots[one["id"]])} for one in rows]

    def _shot_turn(self, camera, shot):
        """這些點是在轉幾度的畫面上點的。"""
        if shot is None:
            return self.store.turn(camera)
        if shot not in self.shots or not shot.startswith(f"{camera}-"):
            raise geo.Refused("old-shot", device=f"camera.{camera}")
        return self.shots[shot][1]

    def solve_camera(self, camera, points, checks, shot=None):
        turn = self._shot_turn(camera, shot)
        fit = [key for key in geo.CROSSES[camera] if key not in geo.CHECK_IDS]
        points, checks = self._spots(camera, points, fit), self._spots(camera, checks, geo.CHECK_IDS)
        result = geo.judge_camera(camera, points, checks)
        if result["model"]:
            result["model"]["turn"] = turn
        if result["pass"]:
            self.store.prove(f"camera.{camera}", {"model": files.digest(result["model"]), "points": points, "checks": checks, "errors": result["checks"]})
        return {"ok": True, "result": result}

    def check_camera(self, camera, calibration=None, point=None, shot=None):
        self._shot_turn(camera, shot)
        spot = self._spots(camera, [point], ["A"])[0]
        matrix = self.store.camera_matrix(camera)
        if matrix is None:
            raise geo.Refused("not-calibrated")
        limit = geo.CAMERA_LIMIT[camera]
        error = math.dist(geo.to_world(matrix, spot["pixel"]), spot["world"]) + (8 if self.take(f"bump.{camera}") else 0)
        return {"ok": True, "result": {"pass": error <= limit, "limit": limit, "error": error}}

    # ---- 第 4 關 ----
    def _rough(self, arm, world):
        """還沒對點：只知道大概。模擬故意差一點，真的用原本那組的換算。"""
        if self.real:
            config = self.store.original_config()
            a, b = files.affine_of(config, arm)
            return geo.apply_affine([a, b], (world[0], world[1] - self.store.rail))
        x, y = geo.apply_affine(geo.drawn_affine(arm), world)
        turn = math.radians(0.8)
        return [x * math.cos(turn) - y * math.sin(turn) + 4, x * math.sin(turn) + y * math.cos(turn) - 3]

    def _predict(self, arm, world, points, saved):
        if saved and not points:
            matrix = self.store.arm_part(arm)["matrix"]
            if matrix is None:
                raise geo.Refused("not-calibrated")
            return geo.apply_affine(matrix, world)
        matrix = geo.fit_affine(points) if points and len(points) >= 3 else None
        if matrix:
            return geo.apply_affine(matrix, world)
        base = self._rough(arm, world)
        return [v + sum(p["arm"][k] - self._rough(arm, p["world"])[k] for p in points) / len(points) if points else v for k, v in enumerate(base)]

    def _points(self, rows):
        return [{"id": str(one["id"]), "world": [geo.number("X", one["world"][0]), geo.number("Y", one["world"][1])], "arm": [geo.number("X", one["arm"][0]), geo.number("Y", one["arm"][1])]} for one in rows or []]

    def travel(self, arm, x, y, z, zone, speed):
        """先升高、繞過底座旁邊、再降下。每一段出發前都先確認搆得到。"""
        link, high = self.links[arm], max(self.belt_z(arm, self.world_y(arm, x, y)) + SAFE, z)
        here = dict(link.xyz)
        self.allow_down(arm, x, y, z, zone)
        self.allow_down(arm, x, y, high, zone)
        route = []
        if math.dist((here["x"], here["y"]), (x, y)) > 1:
            if here["z"] < high - 1:
                route.append((here["x"], here["y"], high, "升高"))
            up = max(high, here["z"])
            stops = dynamic_core.travel_waypoints((here["x"], here["y"]), (x, y))
            if any(px < 0 and abs(math.degrees(math.atan2(py, px))) > 110 for px, py in stops):
                # 盒子到盒子：短的那一邊在底座後面，手臂轉不過去，改從前面繞
                front = (190.0, 0.0)
                stops = [*dynamic_core.travel_waypoints((here["x"], here["y"]), front), *dynamic_core.travel_waypoints(front, (x, y))]
            route += [(px, py, up, "橫移") for px, py in stops]
        route.append((x, y, z, "降下"))
        pose = link.pose
        for *spot, _ in route:  # 整條路都走得到才出發，不走到一半才發現
            pose = geo.move_tip(pose, *spot)
            if not geo.reachable(pose):
                raise geo.Refused("unreachable")
        for *spot, label in route:
            link.line_to(*spot, speed * 60, label, there=True)

    def go_world(self, arm, world, height, points=None, saved=False, zone="belt", cross=None, lane=None, speed=20, confirmed=None):
        with self.doing(f"arm.{arm}", None, arm, confirmed):
            geo.inside("速度", speed, geo.SPEED, "")
            self.steady(arm)
            world, points = [geo.number("X", world[0]), geo.number("Y", world[1])], self._points(points)
            want = self._predict(arm, world, points, saved is True)
            z = self.store.surface(arm, world[1]) + geo.inside("離皮帶", height, (5, 200), "mm")
            zone = "bin" if zone == "bin" else "belt"
            key = None
            if saved is True:
                pass  # 沿用上次的快速核對只是看準不準：蓋掉原來量的那一筆，寫設定前就會核對不上
            elif cross and re.fullmatch(r"(fit\.[1-9]|check\.[AB])", str(cross)):
                key = f"aim.{arm}.{cross}"
            elif lane in geo.LANES:
                key = f"aim.{arm}.height.{lane}"
            elif zone == "bin":
                key = "aim.{}.bin.{}".format(arm, min(geo.PRODUCTS, key=lambda p: math.dist(geo.BINS[arm, p], world)))
            self.aim = None
            if self.world and cross:  # 模擬：貼紙差一點點，或故意貼歪
                off = [6, 5] if self.take(f"{'cross' if cross.startswith('fit') else 'check'}.{arm}") else [round(0.7 * simworld.wobble(f"{arm}{cross}{k}"), 2) for k in "xy"]
                self.put(paper={**self.paper, f"arm.{arm}.{cross}": off})
            self.travel(arm, want[0], want[1], z, zone, speed)
            self.aim = key and {"arm": arm, "key": key, "world": world, "want": want}
            self._moved(arm, None)
            return {"ok": True, "want": want}

    def solve_arm(self, arm, points):
        return {"ok": True, "result": geo.judge_arm(self._points(points))}

    # ---- 第 5 關 ----
    def _lane_of(self, arm, lane, product):
        if geo.LANE_ARM.get(lane) != arm or product not in geo.PRODUCTS:
            raise geo.Refused("bad-request")

    def find_item(self, arm, lane, product):
        self._lane_of(arm, lane, product)
        with self.doing(f"camera.{arm}", f"find.{arm}", cameras=(arm,)):
            self.put(item=None)
            matrix, part, lanes = self.store.camera_matrix(arm), self.store.arm_part(arm), self.store.lanes()
            if matrix is None or part["pickX"] is None:
                raise geo.Refused("not-calibrated", device=f"camera.{arm}")
            (y0, y1), key = lanes[lane], secrets.token_hex(3)
            if self.world:  # 模擬：有人照畫面放了一件，放得不會剛剛好
                self.world.crosses, wob = {}, simworld.wobble
                x, y = part["pickX"] + 9 * wob(key), (y0 + y1) / 2 + 4 * wob(key + "y")
                self.world.still = None if self.take("find") else {"product": product, "bad": False, "x": x, "y": y, "at": "belt"}
                time.sleep(0.3)
            frame = self.frame(arm)
            if frame is None:
                raise geo.Refused("camera-missing", device=f"camera.{arm}")
            at = eyes.find_item(self.detector, self.store.model(), frame, matrix, (part["pickX"], (y0 + y1) / 2), geo.CLASS_OF[product], (y0, y1))
            if at is None:
                raise geo.Refused("not-found", device=f"camera.{arm}")
            self.put(item={"id": f"item-{key}", "product": product, "bad": False, "arm": arm, "lane": lane, "x": at[0], "y": at[1], "at": "belt", "bin": None})
            return {"ok": True, "item": {"product": product, "lane": lane, "x": at[0], "y": at[1]}}

    def pick_once(self, arm, item, speed, confirmed=None):
        lane, product = (item or {}).get("lane"), (item or {}).get("product")
        self._lane_of(arm, lane, product)
        with self.doing(f"arm.{arm}", f"pick.{arm}", arm, confirmed):
            geo.inside("速度", speed, geo.SPEED, "")
            if not self.item or any(self.item[k] != item.get(k) for k in ("x", "y", "lane", "product")):
                raise geo.Refused("not-found", device=f"camera.{arm}")  # 只夾鏡頭剛剛找到的那一件
            self.steady(arm)
            self.aim = None
            config, part = self.store.draft(arms=(arm,)), self.store.arm_part(arm)
            at = geo.apply_affine(part["matrix"], (item["x"], item["y"]))
            zone = "belt"
            row = config["arms"][arm]
            surface = row["lanes"][lane]["belt_z"]
            self.allow_down(arm, at[0], at[1], surface + row["heights_above_belt_mm"]["pick"][geo.CLASS_OF[product]], zone)
            box = part["bins"][product]
            self.allow_down(arm, box[0], box[1], surface + row["heights_above_belt_mm"]["release"], "bin")
            held = [not self.world]
            miss, drop = (self.take("miss"), self.take("drop")) if self.world else (False, False)
            place = list(geo.BINS[arm, product])

            def after(label):
                if not self.world:
                    return
                if label == "down-pick":
                    held[0] = self.world.held_by(arm) and not miss
                    if held[0]:
                        self.world.still["at"] = "held"
                        self.put(item={**self.item, "at": "held"})
                elif label == "travel-box" and held[0] and drop:
                    held[0] = False
                    self.world.still = None
                    self.put(item={**self.item, "at": "floor"})

            def on_state(_arm, text, _item):
                if self.world and text == dynamic.BACK and held[0]:
                    self.world.still = None
                    self.put(item={**self.item, "at": "bin", "bin": place})

            try:
                dynamic.one_cycle(self.links[arm], config, arm, lane, geo.CLASS_OF[product], at, True, on_state, after, speed)
            except ArmError:  # 停在半路：吸盤不能一直開著
                if self.links[arm].link == "on":
                    with contextlib.suppress(ArmError):
                        self.links[arm].blow("off")
                raise
            self.links[arm].joints_to([0.0] * 6, speed * 60, "回原點姿勢")
            if not self.world:
                self.put(item=None)

    # ---- 第 6 關 ----
    def _models(self):
        with self.models_lock:  # 兩處同時第一次讀，只讓一個去檢查和存
            if self.models is None:
                cache_file = self.store.root / "models.json"
                cache, rows = files.read_json(cache_file, {}), []
                for path in [files.PICKING / "best (9).pt", *sorted((files.CONTROL / "models" / "presentation").glob("*.pt")), *sorted((self.store.root / "models").glob("*.pt"))]:
                    mark = f"{path.name}:{path.stat().st_size}:{path.stat().st_mtime_ns}"
                    if mark not in cache:
                        got = self.detector.ask(path)
                        cache[mark] = got["names"] if got["ok"] else []
                    rows.append({"id": path.stem, "name": path.stem, "classes": [geo.PRODUCT_OF.get(name, name) for name in cache[mark]], "path": str(path)})
                files.write_json(cache_file, cache)
                self.models = rows
            return self.models

    def list_models(self):
        try:
            now = Path(self.store.model()).stem
        except geo.Refused:  # 選過的那個找不到：照樣列出來，才能重選
            now = None
        return {"ok": True, "models": [{**{k: v for k, v in one.items() if k != "path"}, "now": one["id"] == now} for one in self._models()]}

    @staticmethod
    def _enough(names):
        """三類都要有，名稱要和 08 的程式用的一樣，不然運轉時才會打不開。"""
        missing = [one for one in ("tape", "eraser", "defect") if geo.CLASS_OF.get(one, one) not in names]
        if missing:
            raise geo.Refused("model-short", missing=missing)

    def take_model(self, name, part, page=None):
        """網頁送來的模型檔。不放進 ACTIONS：路徑只能由後端自己給。"""
        self.asking.page = page
        try:
            return self.add_model(name, part)
        except Cancelled:
            return {"ok": False, "cancelled": True, "failures": []}
        except geo.Refused as no:
            return refuse(no.extra.get("device", "server"), no.code, **{k: v for k, v in no.extra.items() if k != "device"})

    def add_model(self, name, part):
        """匯入模型：part 是剛收下的檔。打得開、三類都認得才留下來；檔案放在 V4 自己的資料夾。"""
        with self.doing("server", "model"):
            got = self.detector.ask(part)
            if not got["ok"]:
                self.detector.close()  # 壞檔可能還被抓著
                raise geo.Refused("model-broken")
            if got.get("task") not in ("detect", "segment"):
                raise geo.Refused("model-kind")
            self._enough(got["names"])
            rows, size = self._models(), part.stat().st_size
            for one in rows:  # 同一個檔案匯入第二次：用原來那個
                if Path(one["path"]).stat().st_size == size and filecmp.cmp(one["path"], part, shallow=False):
                    return {"ok": True, "id": one["id"], "had": True}
            taken, stem = {one["id"].lower() for one in rows}, model_name(name)
            id = next(one for one in (stem, *(f"{stem}-{n}" for n in range(2, 1000))) if one.lower() not in taken)
            with self.models_lock:
                os.replace(part, self.store.root / "models" / f"{id}.pt")
                self.models = None
            return {"ok": True, "id": id, "had": False}

    def use_model(self, id):
        with self.doing("server", "model"):
            model = next((one for one in self._models() if one["id"] == id), None)
            got = self.detector.ask(model["path"]) if model and not self.take("model") else {"ok": False}
            if not got["ok"]:
                raise geo.Refused("model-broken")
            self._enough(got["names"])
            self.close_eye()
            self.store.prove("model", {"id": id, "path": model["path"]})

    def open_eye(self):
        """第 6、7 關的辨識：和動態用同一支程式，手臂不動。開一次，連續用。"""
        self.eye_used = time.time()
        sign = self._eye_sign()
        if self.eye and self.eye.alive:
            if sign == self.eye_sign:
                return
            self.close_eye()  # 換了校正組、模型或滑道：開著的那個還在用舊的
        matrix = self.store.camera_matrix("main", raw=True)
        if matrix is None:
            raise geo.Refused("not-calibrated", device="camera.main")
        folder = self.store.root / "eye"
        config = self.store.before()
        config["render"]["enabled"] = False
        config["vision"]["model_path"], config["vision"]["save_item_images"] = self.store.model(), False
        self.store.apply_conf(config)
        for row in config["lanes"]:
            row["y_min_mm"], row["y_max_mm"] = self.store.lanes()[row["id"]]
        files.write_json(folder / "cameras.json", {"devices": {files.CAMERA_ID["main"]: {"frame_size": list(geo.FRAME), "homography": matrix}}})
        self.cameras.lend_main()
        config["camera"].update(homography_file=str(folder / "cameras.json"), device_id=files.CAMERA_ID["main"], index=self._main_index())
        files.write_json(folder / "config.json", config)
        self.eye_seen, self.eye_tracks = [], {}
        self._live_conf()
        self.eye_sign = sign
        self.eye = eyes.Vision(folder / "config.json", folder, self.world and self.world.camera_file, self._eye_heard, lambda code: None)
        if not self.eye.wait_ready():
            print("[辨識]", self.eye.lines[-5:], flush=True)
            self.close_eye()
            raise geo.Refused("vision-failed", device="camera.main")

    def _eye_sign(self):
        """辨識是照哪一組校正、哪個模型、哪四道開的。"""
        return files.digest([self.store.group, self.store.camera_matrix("main", raw=True), self.store.model(), self.store.lanes()])

    def _live_conf(self):
        """開著的辨識馬上改用新的信心值，不用重開。"""
        conf = self.store.conf()
        files.write_json(((self.run or self.starting).folder if self.run or self.starting else self.store.root / "eye") / "conf.json", {"item": conf["item"], "defect": {geo.CLASS_OF[name]: value for name, value in conf.items() if name != "item"}})

    def get_conf(self):
        return {"ok": True, "conf": self.store.conf(), "limits": {name: list(limit) for name, limit in files.CONF.items()}}

    def set_conf(self, conf=None):
        """調信心值：開著的辨識馬上跟著變。只記下來；寫進設定檔是下次啟動、人確認之後。"""
        self.need_claim()
        clean = self.store.set_conf(conf)
        self._live_conf()
        return {"ok": True, "conf": clean}

    def try_vision(self):
        """第 6 關「試看」：辨識開著，主鏡頭畫面上有框。每幾秒叫一次，沒人叫了就自己關。"""
        self.need_claim()
        if self.eye and self.eye.alive and self.eye_sign == self._eye_sign() and not self.busy and self.run is None:
            self.eye_used = time.time()
        else:
            with self.doing("camera.main", "model", cameras=("main",)):
                self.open_eye()
        if self.world and time.time() - self.try_placed > 7:  # 模擬：每隔幾秒放一件，才有東西可看
            self.try_count, self.try_placed = self.try_count + 1, time.time()
            self.world.place(("eraser", "tape")[self.try_count % 2], self.try_count % 4 >= 2, list(geo.LANES)[self.try_count % 4])
        return {"ok": True}

    def _main_index(self):
        index = self.cameras.main_index()
        if index is None:
            self.cameras_state["main"] = "fail"
            raise geo.Refused("camera-missing", device="camera.main")
        return index

    def close_eye(self):
        eye, self.eye = self.eye, None
        if eye:
            eye.stop()
            if self.world:
                self.world.clear_belt()
            if self.claimed and self.cameras_state["main"] == "ok" and not self.cameras.take_main_back():
                self.cameras_state["main"] = "fail"
                self.tell()

    def _eye_heard(self, message):
        with self.eye_news:
            if message["type"] == "track":
                self.eye_tracks[message["event_id"]] = message
            elif message["type"] == "line":
                lost = eyes.never_clear(message["text"])
                if lost:
                    self.eye_seen.append({**lost, "speed_full_mm_s": None, "speed_full_span_s": 0, "speed_full_n": 0})
                    self.eye_news.notify_all()
            elif message["type"] == "gone":
                track = self.eye_tracks.pop(message["event_id"], None)
                if track:
                    self.eye_seen.append({**track, "status": message["status"], "product": message["product"], "lane": message["lane"]})
                    self.eye_news.notify_all()

    def _next_item(self, mine, limit):
        until = time.time() + limit
        with self.eye_news:
            while not self.eye_seen:
                if mine != self.turn:
                    raise Cancelled
                if not self.eye or not self.eye.alive:
                    raise geo.Refused("vision-failed", device="camera.main")
                if time.time() > until:
                    return None
                self.eye_news.wait(0.3)
            return self.eye_seen.pop(0)

    def judge_next(self, expect, model=None):
        product, bad, lane = expect["product"], expect["bad"] is True, expect["lane"]
        self._lane_of(geo.LANE_ARM.get(lane), lane, product)
        with self.doing("camera.main", "watch", cameras=("main",)) as mine:
            self.open_eye()
            self.eye_seen.clear()
            watch = {"id": f"watch-{secrets.token_hex(3)}", "product": product, "bad": bad, "lane": lane, "ms": 9000, "verdict": None}
            if self.world:
                quirk = "blur" if self.take("blur") else "wrong" if self.take("wrong") else None
                self.world.quirks = [quirk] if quirk else []
                self.world.place(product, bad, lane)
                watch["ms"] = round(self.world.seconds_in_view(product) * 1000)
            self.put(watch=watch)
            try:
                got = self._next_item(mine, 40 if self.world else 90)
            finally:
                self.eye_used = time.time()
            if got is None:
                self.put(watch=None)
                raise geo.Refused("no-item", device="camera.main")
            same = got["product"] == geo.CLASS_OF[product]
            verdict = dynamic.VERDICT[got["status"]] if same else "unknown"
            if same and verdict != "unknown" and got["lane"] != lane:  # 道認錯，第 8 關會交給錯的手臂
                verdict = "lane"
            self.put(watch={**watch, "verdict": verdict})
            time.sleep(0.4)
            return {"ok": True, "verdict": verdict}

    # ---- 第 7 關 ----
    def time_belt(self, distance, seconds):
        """人用碼表量：橡皮擦走過尺上兩個記號要幾秒。輸送帶是定速，以這個為準。"""
        distance, seconds = geo.inside("距離", distance, (200, 3000), "mm"), geo.inside("秒數", seconds, (3, 600), "秒")
        speed = round(distance / seconds, 2)
        geo.inside("帶速", speed, BELT_RANGE, "mm/s")
        self._keep_trial("trials.belt", speed)
        return {"ok": True, "trial": {"speed": speed, "seconds": round(seconds, 2), "distance": round(distance, 1)}}

    def type_belt(self, speed):
        """已經知道帶速，直接輸入。"""
        speed = round(geo.inside("帶速", speed, BELT_RANGE, "mm/s"), 2)
        self._keep_trial("trials.typed", speed)
        return {"ok": True, "speed": speed}

    def measure_belt(self):
        """鏡頭測到的帶速：只當參考，不拿來寫設定，也不擋任何事。"""
        with self.doing("camera.main", "belt", cameras=("main",)) as mine:
            self.open_eye()
            self.eye_seen.clear()
            if self.world and not self.take("belt.none"):
                self.world.place("eraser", False, "L3")
                self.put(watch={"id": f"belt-{secrets.token_hex(3)}", "product": "eraser", "bad": False, "lane": "L3", "ms": round(self.world.seconds_in_view("eraser") * 1000), "verdict": None})
            try:
                got = self._next_item(mine, 22 if self.world else 90)
            finally:
                self.eye_used = time.time()
                self.put(watch=None)
            # 至少看滿 3 秒、15 張完整畫面才算一趟
            if got is None or got["product"] != "eraser" or got["speed_full_span_s"] < 3 or got["speed_full_n"] < 15:
                raise geo.Refused("no-eraser", device="camera.main")
            if self.world:
                got = self.world.misread(got)
            return {"ok": True, "speed": round(got["speed_full_mm_s"], 2)}

    def _keep_trial(self, key, value):
        self.store.prove(key, [*(self.store.proof.get(self.store.group, {}).get(key) or [])[-40:], value])

    def time_arm(self, arm, lane=None, product="eraser", speed=50, confirmed=None):
        lane = lane or TIMED.get(arm)
        self._lane_of(arm, lane, product)
        with self.doing(f"arm.{arm}", f"time.{arm}", arm, confirmed):
            geo.inside("速度", speed, geo.SPEED, "")
            self.steady(arm)
            self.aim, config = None, self.store.draft(arms=(arm,))
            if self.take(f"time.{arm}"):
                self.world.arms[arm].late = 0.4
            try:
                descend, cycle = dynamic.one_cycle(self.links[arm], config, arm, lane, geo.CLASS_OF[product], None, False)
            finally:
                if self.world:
                    self.world.arms[arm].late = 0.0
            descend, cycle = round(descend, 2), round(cycle, 2)
            self._keep_trial(f"trials.{arm}", descend)
            return {"ok": True, "trial": {"descend": descend, "cycle": cycle}}

    # ---- 第 8 關與展示 ----
    def _proven_timing(self, belt):
        """帶速要是這裡計時量過、或人自己輸入過的。原本那組的帶速沿用它自己的。"""
        saved = (self.store.data("timing").get("belt") or {})
        if abs(belt - (saved.get("speed") or 0)) > 0.02:
            raise geo.Refused("not-calibrated", what=["timing.belt"])
        if saved.get("how") == "typed":
            if not self.store.proven_any("trials.typed", lambda rows: any(abs(value - belt) <= 0.02 for value in rows or [])):
                raise geo.Refused("not-calibrated", what=["timing.belt"])
            return
        trials = saved.get("trials") or []
        if not trials:
            if abs(belt - self.store.original_config()["belt"]["speed_mm_s"]) > 0.02:
                raise geo.Refused("not-calibrated", what=["timing.belt"])
        elif abs(statistics.median(trials) - belt) > 0.02 or not all(self.store.proven_any("trials.belt", lambda rows: value in rows) for value in trials):
            raise geo.Refused("not-calibrated", what=["timing.belt"])

    def start_dynamic(self, mode, belt=None, lead=None, toBox=True, live=False, auto=False, confirmed=None, calibrated=None, write=None, arms=None, side=None, pair=False, extra=0.5):
        if mode not in ("check", "dry", "live", "mix", "show"):
            raise geo.Refused("bad-request")
        with self.lock:
            if self.run is not None:
                raise geo.Refused("dynamic")
            if self.busy:
                raise geo.Refused("busy")
        if calibrated is not True or not self.store.passed("dynamic"):
            raise geo.Refused("not-calibrated")
        if mode == "show" and self.store.row("dynamic").get("status") != "passed":
            raise geo.Refused("not-calibrated")
        if not self.ready():
            raise geo.Refused("not-ready")
        if confirmed is not True:
            raise geo.Refused("not-confirmed")
        arms = list(geo.ARMS) if arms is None else arms
        self.known(arms)
        live = live is True and mode in ("live", "mix", "show")
        lead = {arm: geo.inside("提前量", (lead or {}).get(arm), LEAD_RANGE, "秒") for arm in geo.ARMS}
        side, extra = self._side(side), geo.inside("第 4 道", extra, EXTRA_RANGE, "秒")
        pair = pair is True and mode != "check"
        if pair and ("right" not in arms or toBox is False):
            raise geo.Refused("bad-request")
        belt = geo.inside("帶速", belt, BELT_RANGE, "mm/s")
        self._proven_timing(belt)
        wrong = self.store.verify()
        if wrong:
            print("[核對] 對不上：", wrong, flush=True)
            raise geo.Refused("mismatch", what=wrong)
        config = self.store.draft(belt, lead)
        for arm in geo.ARMS:
            dynamic.points_of(config, arm)  # 高度、點位不能跑的，還沒寫入就先退回
        if pair:
            dynamic.pair_points(config)  # 不必先空跑：舊版在現場吸過（使用者 2026-12-30）
        token = self.store.token(config)
        if self.store.proof.get(self.store.group, {}).get("confirmed") != token:
            changes = self.store.changes(config)
            if write != token:
                raise geo.Refused("config-confirm", token=token, changes=changes, group=self.store.group, copy=self.store.group == "original")
            self.store.write(config, token)
        with self.doing("server", "start"):
            self.close_eye()
            self.aim = None
            if mode != "check":
                self.steady(*arms)
            run_id = f"run-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
            if self.store.group == "original":
                config["camera"]["homography_file"] = str(self.store.original / "cameras.json")
            cycles = {arm: ((self.store.data("timing").get("arms") or {}).get(arm) or {}).get("cycle") for arm in geo.ARMS}
            if self.world:
                self.world.crosses, self.world.still = {}, None
                self.world.clear_belt()
            self.put(item=None, watch=None)
            self.cameras.lend_main()
            config["camera"]["index"] = self._main_index()
            run = dynamic.Run(run_id, self.runs / run_id, config, mode, toBox is not False, live, lead, self.links, cycles, self.world and self.world.camera_file,
                              self._run_closed, self.world and self._gap, self.world and self._truth, self.store.shift(), self.world and self.world.misread, tuple(arms), side, extra if pair else None)
            self.starting = run
            self.tell()
            try:
                run.begin()
            except geo.Refused as no:
                self.cameras.take_main_back()
                if no.code == "start-cancelled":
                    raise Cancelled from None
                raise
            finally:
                self.starting = None
            self.last_show = None
            self.show_run = run
            self.run = run
            if self.world:
                self.world.quirks = [one[5:] for one in ("line.blur", "line.slip") if self.take(one)]
                run.delay_next = self.take("line.late")
                for arm in geo.ARMS:
                    if self.take(f"line.arm.{arm}"):
                        self.world.arms[arm].fault = "alarm"
                if auto is True:
                    self.world.start_auto()
        self.tell()
        return {"ok": True, "run": run_id}

    @staticmethod
    def _side(side):
        return {arm: geo.inside("左右", (side or {}).get(arm, 0), SIDE_RANGE, "mm") for arm in geo.ARMS}

    def switch_run(self, mode, live=False, toBox=True, pair=False, extra=0.5, confirmed=None):
        """運轉中換模式：馬上回，手臂做完手上這件才換（看 snapshot 的 run.switching）。從只看換成會動的，要再確認人員。"""
        self.need_claim()
        if mode not in ("check", "dry", "show"):
            raise geo.Refused("bad-request")
        extra = geo.inside("第 4 道", extra, EXTRA_RANGE, "秒")
        with self.lock:
            run = self.run
            if run is None or run.ending:
                raise geo.Refused("not-ready")
        pair = pair is True and mode != "check"
        if pair:
            if "right" not in run.all:
                raise geo.Refused("bad-request")
            dynamic.pair_points(run.config)
        if mode != "check" and not run.workers:
            if confirmed is not True:
                raise geo.Refused("not-confirmed")
            for arm in run.all:
                if self.links[arm].link != "on" or self.links[arm].home != "yes":
                    raise geo.Refused("not-ready", device=f"arm.{arm}")
            self.steady(*run.all)
        run.switch(mode, live is True and mode == "show", extra if pair else None)
        return {"ok": True}

    def set_lead(self, lead=None, side=None, extra=None):
        """運轉中改提前量、左右：下一件就用新的。只改這次運轉，寫進設定檔是下次啟動、人確認之後。"""
        self.need_claim()
        lead = {arm: geo.inside("提前量", (lead or {}).get(arm), LEAD_RANGE, "秒") for arm in geo.ARMS}
        side = None if side is None else self._side(side)
        extra = None if extra is None else geo.inside("第 4 道", extra, EXTRA_RANGE, "秒")
        with self.lock:
            if self.run is None:
                raise geo.Refused("not-ready")
            self.run.set_lead(lead, side, extra)
        return {"ok": True, "lead": lead}

    def end_dynamic(self):
        with self.lock:
            run = self.run
            if run is None and self.starting:  # 還在載入辨識：手臂還沒動，直接取消
                self.starting.abort.set()
                return
            if run is None or run.ending:
                raise geo.Refused("not-ready")
            run.ending = True
        if self.world:
            self.world.auto = None
        self.tell()
        if not run.end(0.3 if self.take("line.end") else dynamic.END_LIMIT):  # line.end：模擬「等不到停好」
            raise geo.Refused("end-timeout")

    def _run_closed(self, run):
        """收尾。中間哪一步出錯都要把主鏡頭拿回來、把「運轉中」拿掉，不然整個工作台會卡住。"""
        try:
            self._keep_walked(run)
        except OSError as error:
            print(f"[存檔] 走過的路線沒存成 {error!r}", flush=True)
        finally:
            if self.world:
                self.world.clear_belt()
            if not self.cameras.take_main_back():
                self.cameras_state["main"] = "fail"
            self.put(run=None)

    def _keep_walked(self, run):
        if run.mode == "dry" and run.to_box and not run.issues and not run.switched:  # 中途換過模式的不算
            for arm in geo.ARMS if run.pair is None else ("left",):  # 兩道、兩種物品的完整路線都空跑過，這支手臂才算走過
                walked = {(one["lane"], one["product"]) for one in run.items.values() if one["arm"] == arm and one["result"] == "done"}
                old = self.store.proven("walked") or {}
                mark = self.store.path_mark(run.config, arm)
                seen = set(map(tuple, old.get(f"{arm}.seen", []))) if old.get(f"{arm}.mark") == mark else set()
                seen |= walked
                self.store.prove("walked", {**old, f"{arm}.mark": mark, f"{arm}.seen": sorted(seen), **({arm: mark} if len(seen) >= 4 else {})})

    def read_show(self):
        run = self.show_run
        if run is not None:
            snap = run.snapshot()
        else:
            snap = self.last_show or {"run": None, "t": 0, "rate": 1, "counts": {"ok": 0, "ng": 0, "unknown": 0}, "arms": {arm: {"done": 0, "missed": 0} for arm in geo.ARMS},
                                      "boxes": {f"{arm}.{p}": 0 for arm in geo.ARMS for p in geo.PRODUCTS}, "missed": {}, "items": [], "issues": [], "running": {"vision": False, "arm": False}, "quiet": 0, "values": None}
        return {**snap, "unlocked": self.store.row("dynamic").get("status") == "passed", "sim": not self.real}

    def get_tune(self):
        return {"ok": True, "tune": self.store.tune(), "limits": {key: list(limit) for key, limit in files.TUNE.items()}, "belt": list(BELT_RANGE)}

    def set_tune(self, arms=None, first=None):
        """運轉設定。只記下來；真的寫進設定檔，是下次啟動時列出欄位、人按了確認之後。"""
        self.need_claim()
        if self.run or self.busy:
            raise geo.Refused("busy")
        return {"ok": True, "tune": self.store.set_tune(arms, first)}

    def restore_config(self, write=None):
        """回到上一份設定。先把會變的欄位給人看，按了確認（write＝看過的那一份）才換。"""
        if self.run or self.busy:
            raise geo.Refused("busy")
        source, rows = self.store.last_kept()
        token = files.digest([source.name, rows])[:24]
        if write != token:
            raise geo.Refused("config-confirm", token=token, changes=rows, group=self.store.group, copy=False, restore=source.name)
        self.close_eye()
        name, stages = self.store.restore(token)
        return {"ok": True, "restored": name, "stages": stages}

    # ---- 只有模擬才有 ----
    def take(self, key):
        if key in self.faults:
            self.faults.discard(key)
            self.tell()
            return True
        return False

    def _on_belt(self, row):
        """辨識看到的這一件，是模擬皮帶上的哪一件。"""
        if "sim_" not in row and "last_" in row:
            t, x = row["last_"]
            with self.world.lock:
                near = min((one for one in self.world.belt if one["lane"] == row["lane"]), key=lambda one: abs(self.world.x_of(one, t) - x), default=None)
            if near:
                row["sim_"] = near
        return row.get("sim_")

    def _gap(self, row, touch):
        """吸盤碰到帶面那一刻，物品過頭幾 mm（負的＝還沒到）。"""
        item = self._on_belt(row)
        return None if item is None else round(self.world.x_of(item, touch) - (row.get("pick_x_") or self.store.arm_part(row["arm"])["pickX"]), 1)

    def _truth(self, row, live, t):
        item, gap = self._on_belt(row), row.get("gap_")
        return {"bad": item["bad"] if item else row["verdict"] == "defect", "held": not (item and item["slip"]) and (gap is None or abs(gap) <= GRAB), "fell": None, "gap": gap}

    def sim_fault(self, key, on=True):
        """下一次會失敗。鏡頭、手臂的問題直接發生在模擬設備上。"""
        kind, _, who = key.partition(".")
        if kind == "camera":
            (self.world.missing_cameras.add if on else self.world.missing_cameras.discard)(who)
            self.world.flush()
        elif kind == "link":
            self.world.arms[who].plugged = not on
        elif kind in ("home", "move"):
            self.world.arms[who].fault = kind if on else None
        elif kind == "sense":  # 鏡頭測速不準：一直到關掉為止
            self.world.sense = who if on and who in ("jitter", "bias") else None
        elif self.run and on and kind == "line" and key != "line.end":
            if key.startswith("line.arm."):
                self.world.arms[key[9:]].fault = "alarm"
            elif key == "line.late":
                self.run.delay_next = True
            else:
                self.world.quirks.append(key[5:])
        else:
            (self.faults.add if on else self.faults.discard)(key)

        self.tell()

    def sim_edge(self, arm):
        """模擬：推到範圍邊，試「超出範圍」。"""
        with self.doing(f"arm.{arm}", None, arm, True):
            self.aim = None
            self.links[arm].joints_to([0.0] * 6, 6000, "推到邊")
            self.links[arm].line_to(278.0, 0.0, 150.0, 6000, "推到邊")

    def sim_place(self, pieces, only=False):
        if only is True:  # 不要自動放料，皮帶上只留這次放的
            self.world.auto = None
            self.world.clear_belt()
        if not self.run:
            raise geo.Refused("not-ready")
        for one in pieces:
            self._lane_of(geo.LANE_ARM.get(one["lane"]), one["lane"], one["product"])
        for one in pieces:
            self.world.place(one["product"], one["bad"] is True, one["lane"], min(120.0, float(one.get("wait") or 0)))

    def sim_feel(self, arm, lane):
        z = self.links[arm].xyz["z"] - (7 if f"height.{arm}" in self.faults else 0)
        return {"ok": True, "feel": self.world.feel(arm, lane, z)}

    def sim_drop(self, arm):
        """把線拔掉；過幾秒再插回去，讓重新連線接得上。"""
        self.world.arms[arm].plugged = False
        threading.Timer(4.0, lambda: setattr(self.world.arms[arm], "plugged", True)).start()

    def close(self):
        self.alive = False
        if self.starting:
            self.starting.abort.set()
        if self.run:
            self.run.end()
        for link in self.links.values():
            link.halt()
        if self.eye:
            self.eye.stop()
        self.detector.close()
        for link in self.links.values():
            link.disconnect()
        self.cameras.close()


ACTIONS = {
    "claim": Service.claim, "scanCameras": Service.scan_cameras, "connectArms": Service.connect_arms, "homeArms": Service.home_arms, "verifyConnection": Service.verify_connection,
    "quickCheck": Service.quick_check, "release": Service.release, "turnCamera": Service.turn_camera, "pointAt": Service.point_at, "viewCamera": Service.view_camera, "jog": Service.jog, "jogJoint": Service.jog_joint, "movePose": Service.move_pose,
    "moveTo": Service.move_to, "suction": Service.suction, "freezeCamera": Service.freeze_camera, "refinePoint": Service.refine_point, "solveCamera": Service.solve_camera,
    "checkCamera": Service.check_camera, "goWorld": Service.go_world, "solveArm": Service.solve_arm, "findItem": Service.find_item, "pickOnce": Service.pick_once,
    "listModels": Service.list_models, "useModel": Service.use_model, "judgeNext": Service.judge_next, "measureBelt": Service.measure_belt, "timeBelt": Service.time_belt, "typeBelt": Service.type_belt, "timeArm": Service.time_arm,
    "startDynamic": Service.start_dynamic, "endDynamic": Service.end_dynamic, "restoreConfig": Service.restore_config, "getTune": Service.get_tune, "listDevices": Service.list_devices, "setDevices": Service.set_devices, "getConf": Service.get_conf, "setConf": Service.set_conf, "tryVision": Service.try_vision, "setTune": Service.set_tune, "setLead": Service.set_lead, "switchRun": Service.switch_run, "cameraWindow": Service.camera_window,
}
SIM_ACTIONS = {"sim.fault": Service.sim_fault, "sim.place": Service.sim_place, "sim.feel": Service.sim_feel, "sim.drop": Service.sim_drop, "sim.edge": Service.sim_edge}
