"""不用跑整套的規則：定速、略過第 5 關、鏡頭轉正、還原、兩個網頁、真手臂的底線。約 1 分鐘。
真手臂那幾項：用 real=True 的程式路線，但接的是模擬序列埠；不碰任何真設備。"""
import copy
import math
import os
import random
import sys
import json
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import dynamic  # noqa: E402
import dynamic_core  # noqa: E402
import eyes  # noqa: E402
import geo  # noqa: E402
import simworld  # noqa: E402
import store as files  # noqa: E402
from arms import ArmLink  # noqa: E402
from service import Service  # noqa: E402

YES = {"program": True, "camera": True, "people": True, "estop": True}
row = lambda status="passed", data=None, last=True: {"status": status, "steps": {}, "data": data, "last": {"result": "通過", "at": 1, "data": data} if last else None}


def progress(**stages):
    """原本那組、全部通過的進度；可以換掉其中幾關。"""
    known = {"belt": {"speed": 24.46, "trials": []}, "arms": {arm: {"descend": 1.1, "cycle": 12, "trials": []} for arm in geo.ARMS}}
    base = {stage: row(data=known if stage == "timing" else None) for stage in files.STAGES}
    return {"version": 4, "current": "dynamic", "session": None, "group": "original", "stages": {**base, **stages},
            "groups": [{"id": "original", "name": "原本", "origin": "belt", "verified": True, "stages": None}, {"id": "new-1", "name": "新的 1", "origin": "rail", "verified": False, "stages": {}}]}


class Speed(unittest.TestCase):
    """輸送帶真的定速，鏡頭測速忽高忽低 ±15%、固定偏高 10%：都不能跳過，也不能改到達時間。"""

    def run_table(self, config, sense):
        world = simworld.World()
        world.sense = sense
        lanes = dynamic_core.lanes_from_config(config)
        table = dynamic.Table(config, lanes, geo.ARMS)
        missed = []
        table.on_missed = lambda item, arm: missed.append(item.reason)
        belt, born, seen = config["belt"]["speed_mm_s"], time.time(), []
        for k in range(60):
            t = born + k * 0.12
            message = {"type": "track", "event_id": "a-1", "lane": "L3", "product": "eraser", "status": "NG", "x_mm": 180 + belt * k * 0.12, "y_mm": 96.0, "t": t,
                       "speed_mm_s": belt, "speed_full_mm_s": belt, "speed_full_n": k + 1, "speed_full_span_s": k * 0.12}
            table.handle(world.misread(message))
            seen.append(table.items["a-1"].t_arrive)
        table.handle({"type": "gone", "event_id": "a-1", "status": "NG", "product": "eraser", "lane": "L3"})
        item = table.items["a-1"]
        want = born + (config["arms"]["right"]["pick_x_mm"] - 180) / belt
        self.assertLess(max(abs(t - want) for t in seen), 0.01, "到達時間只能看固定帶速")
        self.assertTrue(dynamic_core.speed_ok(item.measured_speed, belt, float(config["belt"]["speed_tolerance_ratio"])))
        self.assertEqual((missed, item.state), ([], "assigned" if item.state == "assigned" else "pending"))

    def test_speed_reading_never_matters(self):
        with tempfile.TemporaryDirectory() as folder:
            ours = files.Store(folder, False).original_config()
            self.assertEqual((ours["timing"]["use_item_speed"], ours["timing"]["item_speed_weight"]), (False, 0.0))
            self.assertGreaterEqual(ours["belt"]["speed_tolerance_ratio"], 1)
        theirs = files.read_json(files.PICKING / "config.json")  # 就算設定檔是舊的那種寫法，外層也擋得住
        self.assertTrue(theirs["timing"]["use_item_speed"])
        for config in (ours, theirs):
            for sense in (None, "jitter", "bias"):
                self.run_table(config, sense)

    def test_misread_only_changes_speed(self):
        world = simworld.World()
        message = {"speed_mm_s": 24.9, "speed_full_mm_s": 24.9, "x_mm": 200, "t": 1.0}
        self.assertEqual(world.misread(message), message)
        world.sense = "bias"
        self.assertAlmostEqual(world.misread(message)["speed_full_mm_s"], 27.39, delta=0.01)
        world.sense = "jitter"
        got = [world.misread({**message, "event_id": f"e{k // 5}"}) for k in range(200)]
        self.assertGreater(max(one["speed_mm_s"] for one in got) / 24.9, 1.14)
        self.assertLess(min(one["speed_mm_s"] for one in got) / 24.9, 0.86)
        self.assertEqual({(one["x_mm"], one["t"]) for one in got}, {(200, 1.0)})


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.s = self.make()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(self.s.close)

    def make(self):
        return Service(self.folder.name)

    def ok(self, name, **args):
        got = self.s.call(name, args)
        self.assertTrue(got["ok"], (name, args, got))
        return got

    def no(self, code, name, **args):
        before = {arm: link.commands for arm, link in self.s.links.items()}
        got = self.s.call(name, args)
        self.assertFalse(got["ok"], (name, args, got))
        self.assertEqual(got["failures"][0]["code"], code, (name, got))
        self.assertEqual({arm: link.commands for arm, link in self.s.links.items()}, before, "被退回時手臂不能動")
        return got["failures"][0]

    def connect(self):
        self.ok("claim", checks=YES)
        self.ok("scanCameras")
        self.ok("connectArms", ids=["right", "left"])
        self.ok("homeArms", ids=["right", "left"], confirmed=True)


class Rules(Base):
    def test_arms_need_the_four_checks(self):
        for name in ("connectArms", "homeArms"):
            self.no("not-confirmed", name, ids=["right", "left"])
        self.assertEqual([link.link for link in self.s.links.values()], ["off", "off"], "沒確認現場四項，連接都不接")

    def test_home_needs_people_and_known_arm(self):
        self.connect()
        for bad in ([], ["middle"], "right", None):
            for name, more in (("connectArms", {}), ("homeArms", {"confirmed": True})):
                self.no("bad-request", name, ids=bad, **more)
        self.no("not-confirmed", "homeArms", ids=["right"])
        self.no("not-confirmed", "homeArms", ids=["right"], confirmed="yes")
        count = self.s.links["left"].commands
        self.ok("homeArms", ids=["right"], confirmed=True)
        self.assertEqual(self.s.links["left"].commands, count, "只回右臂，左臂不動")

    def test_tilted_arm_cannot_run_a_route(self):
        """六軸轉歪了：自動走位都要退回，回原點後才可以。"""
        s = self.s
        self.connect()
        s.store.save_progress(progress())
        go = {"arm": "right", "world": [geo.BASE["right"]["pickX"], 146], "height": 40, "speed": 50, "confirmed": True}
        self.ok("jogJoint", arm="right", joint=5, step=15, speed=50, confirmed=True)
        self.no("tilted", "goWorld", **go)
        self.no("tilted", "timeArm", arm="right", confirmed=True)
        with self.assertRaises(geo.Refused) as no:
            s.steady("right", "left")
        self.assertEqual((no.exception.code, no.exception.extra["device"]), ("tilted", "arm.right"))
        s.steady("left")
        self.ok("homeArms", ids=["right"], confirmed=True)
        self.ok("goWorld", **go)

    def test_watcher_survives(self):
        """看斷線的那條執行緒：出一次意外也不能停。"""
        self.connect()
        beat, hits = self.s.links["right"].beat, []
        def broken():
            hits.append(1)
            raise RuntimeError("測試")
        self.s.links["right"].beat = broken
        time.sleep(3.6)
        self.assertGreaterEqual(len(hits), 2)
        self.s.links["right"].beat = beat
        self.world_unplug("left")

    def world_unplug(self, arm):
        self.s.world.arms[arm].plugged = False
        time.sleep(3.5)
        self.assertEqual(self.s.links[arm].link, "lost")

    def test_point_on_picture(self):
        """鏡頭畫面上一點在皮帶上的座標：和換算算的一樣；畫面外、沒有這台、還沒校正都不給。"""
        s, store = self.s, self.s.store
        self.assertEqual(self.no("not-calibrated", "pointAt", camera="main", x=0.5, y=0.5)["device"], "camera.main")
        store.save_progress(progress())
        got = self.ok("pointAt", camera="main", x=0.25, y=0.75)
        wide, high = geo.FRAME if store.turn("main") in (0, 180) else geo.FRAME[::-1]
        wx, wy = geo.to_world(store.camera_matrix("main"), (0.25 * (wide - 1), 0.75 * (high - 1)))
        self.assertEqual((got["x"], got["y"]), (round(wx, 1), round(wy - store.shift(), 1)))
        self.assertEqual(got["lane"], next((name for name, (low, top) in store.lanes().items() if low <= wy < top), None))
        self.no("out-of-range", "pointAt", camera="main", x=1.4, y=0.5)
        self.no("bad-request", "pointAt", camera="top", x=0.5, y=0.5)

    def test_wiring(self):
        """認設備：列得出鏡頭和序列埠；對調後照新的認；重複的、沒列出來的不收；連著的時候不能改。"""
        s, store = self.s, self.s.store
        self.connect()
        self.no("busy", "setDevices", ports={"right": "COM5", "left": "COM3"})
        got = self.ok("listDevices")
        self.assertFalse(s.claimed, "列之前先全部斷開")
        self.assertEqual(([one["name"] for one in got["ports"]], len(got["cameras"]), got["now"]["ports"]), (["COM3", "COM5"], 3, {"right": "COM3", "left": "COM5"}))
        self.assertTrue(all(one["picture"] and s.found_shots[one["id"]][:2] == b"\xff\xd8" for one in got["cameras"]))
        cameras = got["now"]["cameras"]
        self.no("bad-request", "setDevices", cameras={**cameras, "left": cameras["right"]})
        self.no("bad-request", "setDevices", ports={"right": "COM3", "left": "COM9"})
        self.assertEqual(self.ok("setDevices", cameras=cameras, ports=got["now"]["ports"])["changed"], {"cameras": False, "ports": False})
        swapped = {**cameras, "left": cameras["right"], "right": cameras["left"]}
        self.assertEqual(self.ok("setDevices", cameras=swapped, ports={"right": "COM5", "left": "COM3"})["changed"], {"cameras": True, "ports": True})
        self.assertEqual((store.wiring()["cameras"], s.links["right"].port_name, s.links["left"].port_name), (swapped, "COM5", "COM3"))
        self.assertEqual(json.loads((store.root / "site.json").read_text(encoding="utf-8"))["wiring"]["ports"], {"right": "COM5", "left": "COM3"})
        self.connect()
        seen, real = s.cameras.grab("left"), s.painter.frame("right", [])
        self.assertEqual(seen.shape, real.shape)
        self.assertLess(abs(seen.astype(int) - real.astype(int)).mean(), 2, "左鏡頭現在看到的是原本右邊那一台")
        self.ok("listDevices")
        self.ok("setDevices", cameras=cameras, ports=got["now"]["ports"])

    def test_confidence(self):
        """信心值：沒調過設定檔不變；調過只變那幾欄，超出範圍不收；開著的辨識拿得到新的值。"""
        s, store = self.s, self.s.store
        store.save_progress(progress())
        lead = {"right": 2.1, "left": 2.6}
        before = store.draft(24.46, lead)
        got = self.ok("getConf")
        self.assertEqual((got["conf"], got["limits"]["eraser"]), ({"item": 0.5, "eraser": 0.15, "tape": 0.25}, [0.1, 0.9]))
        self.no("not-confirmed", "setConf", conf=got["conf"])
        self.connect()
        self.ok("setConf", conf=got["conf"])
        self.assertEqual(json.dumps(store.draft(24.46, lead), sort_keys=True), json.dumps(before, sort_keys=True), "原樣存回去，不能多出任何改動")
        self.no("out-of-range", "setConf", conf={"item": 0.95, "eraser": 0.15, "tape": 0.25})
        self.no("bad-request", "setConf", conf={"item": 0.5})
        self.assertEqual(self.ok("getConf")["conf"], got["conf"], "退回的不能記下來")
        self.ok("setConf", conf={"item": 0.6, "eraser": 0.3, "tape": 0.25})
        after = store.draft(24.46, lead)
        rows = {one["field"]: one["to"] for one in store.differences(before, after, store.cameras(), store.cameras(), "")}
        self.assertEqual(rows, {"vision.product_threshold": 0.6, "vision.defect_conf_by_product.eraser": 0.3})
        self.assertEqual(json.loads((store.root / "eye" / "conf.json").read_text(encoding="utf-8")), {"item": 0.6, "defect": {"eraser": 0.3, "correction-tape": 0.25}})

    def test_run_settings(self):
        """運轉設定：沒調過，設定檔一個字都不變；調過只變那幾欄，超出範圍不收。"""
        s, store = self.s, self.s.store
        store.save_progress(progress())
        lead = {"right": 2.1, "left": 2.6}
        before = store.draft(24.46, lead)
        got = self.ok("getTune")["tune"]
        self.assertEqual((got["arms"]["right"]["travel"], got["arms"]["right"]["down"], got["arms"]["left"]["hover"], got["first"]), (80, 50, 40, {"right": "L3", "left": "L2"}))
        self.no("not-confirmed", "setTune", arms=got["arms"], first=got["first"])
        self.connect()
        self.ok("setTune", arms=got["arms"], first=got["first"])
        self.assertEqual(json.dumps(store.draft(24.46, lead), sort_keys=True), json.dumps(before, sort_keys=True), "原樣存回去，不能多出任何改動")
        arms = json.loads(json.dumps(got["arms"]))
        for key, value in (("travel", 81), ("down", 9), ("hover", 61), ("safe", 79), ("radius", 180), ("down", None), ("travel", "快")):
            self.no("out-of-range" if isinstance(value, (int, float)) else "not-number", "setTune", arms={**arms, "left": {**arms["left"], key: value}}, first=got["first"])
        self.no("out-of-range", "setTune", arms={**arms, "right": {**arms["right"], "hover": 60, "safe": 85}}, first=got["first"])
        self.no("bad-request", "setTune", arms=arms, first={"right": "L1", "left": "L2"})
        self.assertEqual(self.ok("getTune")["tune"], got, "被退回的都沒有記下來")
        arms["right"].update(travel=60, down=30, hover=35, safe=110, radius=140)
        self.ok("setTune", arms=arms, first={"right": "L4", "left": "L2"})
        rows = {one["field"]: one["to"] for one in store.differences(before, store.draft(24.46, lead), {"devices": {}}, {"devices": {files.CAMERA_ID[c]: {"homography": None} for c in geo.CAMERAS}}, "")}
        self.assertEqual(rows, {"arms.right.travel_speed_mm_min": 3600, "arms.right.descend_speed_mm_min": 1800, "arms.right.heights_above_belt_mm.hover": 35, "arms.right.heights_above_belt_mm.safe": 110,
                                "arms.right.min_reach_radius_mm": 140, "lanes.L4.priority": 0, "lanes.L3.priority": 1})
        self.assertEqual(dynamic_core.ArmScheduler("right", dynamic_core.lanes_from_config(store.draft(24.46, lead)), 2.1, 3, 0.5, 0.15).home_lane, "L4", "同時到先吸第 4 道")
        self.assertEqual(self.ok("getTune")["tune"]["arms"]["left"], got["arms"]["left"])

    def test_static_is_optional(self):
        store = self.s.store
        for status in ("skipped", "todo", "recheck", "passed"):
            store.save_progress(progress(static=row(status, last=False)))
            self.assertTrue(store.passed("dynamic"), status)
        for stage in ("manual", "camera", "arm", "vision", "timing"):
            store.save_progress(progress(**{stage: row("skipped")}))
            self.assertFalse(store.passed("dynamic"), f"{stage} 不能略過")

    def test_belt_by_hand(self):
        trial = self.ok("timeBelt", distance=1000, seconds=40.16)["trial"]
        self.assertEqual(trial, {"speed": 24.9, "seconds": 40.16, "distance": 1000.0})
        for wrong in ({"distance": 100, "seconds": 9}, {"distance": 1000, "seconds": 0}, {"distance": 1000, "seconds": 2.9}):
            self.no("out-of-range", "timeBelt", **wrong)
        self.no("out-of-range", "timeBelt", distance=300, seconds=600)  # 慢到不像
        self.no("not-number", "timeBelt", distance="1000", seconds=40)
        self.no("out-of-range", "typeBelt", speed=2)
        self.assertEqual(self.ok("typeBelt", speed=24.456)["speed"], 24.46)
        # 三趟取中位數；某一趟差很多也不擋
        for seconds in (40.2, 46.0):
            self.ok("timeBelt", distance=1000, seconds=seconds)
        speeds = self.s.store.proven("trials.belt")
        check = lambda **belt: (self.s.store.save_progress(progress(timing=row(data={"belt": belt, "arms": {}}))), self.s._proven_timing(belt["speed"]))
        check(speed=sorted(speeds)[1], trials=speeds)
        check(speed=24.46, how="typed", trials=[])
        for fake in ({"speed": 25.5, "trials": [25.5]}, {"speed": 25.5, "how": "typed", "trials": []}):
            with self.assertRaises(geo.Refused):
                check(**fake)

    def test_old_page_cannot_command(self):
        s = self.s
        self.assertFalse(s.stale("", "jog"))
        s.take_page("a")
        self.assertFalse(s.stale("a", "jog"))
        s.take_page("b")
        self.assertTrue(s.stale("a", "jog") and s.stale("a") and s.stale("", "startDynamic"))
        self.assertFalse(s.stale("a", "endDynamic") or s.stale("a", "release"), "舊的那一頁也要能按結束")
        again = Service(self.folder.name)
        self.addCleanup(again.close)
        self.assertTrue(again.stale("a", "jog"), "後端重開也記得是哪一頁")

    def test_page_over_http(self):
        import asyncio
        import json
        import server
        app = server.make_app(self.s, 5999)

        def ask(method, path, body=None):
            got, target = [], path.split("?")
            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http", "path": target[0], "raw_path": target[0].encode(), "query_string": (target[1] if len(target) > 1 else "").encode(),
                     "headers": [(b"host", b"127.0.0.1:5999"), (b"x-v4", b"1"), (b"content-type", b"application/json")], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 5999)}

            async def receive():
                return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

            async def send(message):
                got.append(message)
            asyncio.run(app(scope, receive, send))
            return json.loads(b"".join(one.get("body", b"") for one in got))
        ask("GET", "/api/v4/hello?page=one")
        self.assertTrue(ask("POST", "/api/v4/progress?page=one", progress())["ok"])
        ask("GET", "/api/v4/hello")  # 展示網：不搶
        self.assertTrue(ask("POST", "/api/v4/do/claim", {"id": "1", "page": "one", "args": {"checks": YES}})["ok"])
        ask("GET", "/api/v4/hello?page=two")
        for path, body in (("/api/v4/progress?page=one", progress()), ("/api/v4/do/scanCameras", {"id": "2", "page": "one", "args": {}})):
            self.assertEqual(ask("POST", path, body)["failures"][0]["code"], "old-page")
        self.assertEqual(ask("POST", "/api/v4/do/endDynamic", {"id": "3", "page": "one", "args": {}})["failures"][0]["code"], "not-ready", "結束一定收得到")

    def test_restore(self):
        s, store = self.s, self.s.store
        data = lambda n: progress(vision=row(data={"model": "best (9)", "n": n}))
        first = {**data(1), "group": "new-1"}
        first["stages"]["camera"], first["stages"]["arm"] = row(), row()  # 沿用原本那組的
        store.save_progress(first)
        self.no("no-history", "restoreConfig")

        def write(belt, right):
            config = store.draft(belt, {"right": right, "left": 1.2})
            store.write(config, store.token(config))
        write(24.46, 1.0)
        self.no("no-history", "restoreConfig")
        store.prove("trials.belt", [25.0])
        store.save_progress({**data(2), "group": "new-1"})
        write(25.0, 1.4)
        now = files.read_json(store.group_file("config.json"))
        original = store.check_original()
        asked = self.no("config-confirm", "restoreConfig")
        self.assertEqual({one["field"]: (one["from"], one["to"]) for one in asked["changes"]}, {"belt.speed_mm_s": (25.0, 24.46), "timing.lead_time_s": (1.4, 1.0), "timing.left_lead_offset_s": (-0.2, 0.2), "stages.vision": ("現在量的", "上一份量的")})
        self.assertEqual(files.read_json(store.group_file("config.json")), now, "還沒確認，不能換")
        self.no("config-confirm", "restoreConfig", write="亂填")
        got = self.ok("restoreConfig", write=asked["token"])
        self.assertEqual(files.read_json(store.group_file("config.json"))["belt"]["speed_mm_s"], 24.46)
        self.assertEqual(got["stages"]["vision"]["data"]["n"], 1, "量測結果要一起回來")
        self.assertIsNone(store.proven("confirmed"), "還原後第一次啟動要重新確認")
        self.assertNotIn("trials.belt", store.proof["new-1"])
        # 再按一次就換回來
        asked = self.no("config-confirm", "restoreConfig")
        self.ok("restoreConfig", write=asked["token"])
        self.assertEqual(files.read_json(store.group_file("config.json")), now)
        # 原本那組不能還原，檔案也沒被動過
        store.save_progress(progress())
        self.no("read-only", "restoreConfig")
        self.assertEqual(store.check_original(), original)


class Turn(Base):
    def test_points(self):
        for old in geo.TURNS:
            for new in geo.TURNS:
                back = geo.retwist(geo.retwist((200.5, 333.25), old, new), new, old)
                self.assertAlmostEqual(math.dist(back, (200.5, 333.25)), 0, delta=1e-6)
        # 實機左鏡頭：原始畫面往右是上游、往下是 Y 變大；右鏡頭相反
        for camera, sign in (("left", 1), ("right", -1)):
            raw = lambda x, y: geo.retwist(geo.project(camera, x, y), geo.MOUNT[camera], 0)
            here, up, wide = raw(900, 180), raw(850, 180), raw(900, 200)
            self.assertGreater((up[0] - here[0]) * sign, 5)
            self.assertGreater((wide[1] - here[1]) * sign, 5)

    def test_picture_and_calibration(self):
        s = self.s
        self.connect()
        for camera in geo.CAMERAS:
            raw = s.cameras.grab(camera)
            self.assertEqual(raw.shape[:2], (720, 1280), "鏡頭送出來的一律是橫的")
            self.assertEqual(s.frame(camera).shape[:2], (720, 1280) if camera == "main" else (1280, 720))
        store, rng = s.store, random.Random(5)

        def calibrate(camera, turn):
            shot = self.ok("freezeCamera", camera=camera)["shot"]
            self.assertEqual(shot["size"], list(geo.frame_size(turn)))
            rows = []
            for key, world in geo.CROSSES[camera].items():
                off = s.paper.get(f"camera.{camera}.{key}", (0, 0))
                at = geo.retwist(geo.project(camera, world[0] + off[0], world[1] + off[1]), geo.MOUNT[camera], turn)
                got = self.ok("refinePoint", camera=camera, shot=shot["id"], pixel=[at[0] + rng.uniform(-5, 5), at[1] + rng.uniform(-5, 5)])
                self.assertTrue(got["found"], (camera, turn, key))
                rows.append({"id": key, "pixel": got["pixel"], "world": list(world)})
            return shot["id"], [one for one in rows if one["id"] not in "AB"], [one for one in rows if one["id"] in "AB"]
        for camera in ("left", "right"):
            for turn in (geo.MOUNT[camera], 0):
                self.ok("turnCamera", camera=camera, turn=turn)
                shot, points, checks = calibrate(camera, turn)
                result = self.ok("solveCamera", camera=camera, points=points, checks=checks, shot=shot)["result"]
                self.assertTrue(result["pass"], result)
                self.assertEqual(result["model"]["turn"], turn)
                now = {**progress(camera=row(data={camera: result})), "group": "new-1"}
                store.save_progress(now)
                for back in geo.TURNS:  # 校正後才改方向，換算要自動跟著換
                    self.ok("turnCamera", camera=camera, turn=back)
                    at = geo.retwist(geo.project(camera, 930, 180), geo.MOUNT[camera], back)
                    self.assertLess(math.dist(geo.to_world(store.camera_matrix(camera), at), (930, 180)), 2)
                    raw = geo.retwist(geo.project(camera, 930, 180), geo.MOUNT[camera], 0)
                    saved = store.cameras()["devices"][files.CAMERA_ID[camera]]
                    self.assertLess(math.dist(geo.to_world(saved["homography"], raw), (930, 180 - geo.RAIL)), 2, "存檔的是原始畫面、從鐵邊內側量的換算")
                    self.assertEqual(saved["frame_size"], [1280, 720])
                self.no("old-shot", "refinePoint", camera=camera, shot=shot, pixel=[300, 300])
                self.no("old-shot", "solveCamera", camera=camera, points=points, checks=checks, shot=shot)
        self.no("bad-request", "turnCamera", camera="left", turn=45)
        again = files.Store(self.folder.name, False)
        self.assertEqual(again.turn("left"), geo.TURNS[-1])


LISTING = """
[dshow @ 1] "Integrated Camera" (video)
[dshow @ 1]   Alternative name "@pnp_a"
[dshow @ 1] "OBS Virtual Camera" (none)
[dshow @ 1]   Alternative name "@sw_obs"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@pnp_main"
[dshow @ 1] "GENERAL WEBCAM" (audio, video)
[dshow @ 1]   Alternative name "@pnp_left"
[dshow @ 1] "Microphone" (audio)
[dshow @ 1]   Alternative name "@mic"
"""


class CameraOrder(unittest.TestCase):
    """真鏡頭的編號與開啟。鏡頭是假的，不會打開任何真鏡頭。"""

    def test_numbers(self):
        self.assertEqual([(n, path) for n, _, path in eyes.video_devices(LISTING)], [(0, "@pnp_a"), (1, "@sw_obs"), (2, "@pnp_main"), (3, "@pnp_left")])

    def test_open(self):
        import types
        import numpy as np
        listed, opened, shy = [], [], {"main": 0}
        light, dark = np.full((720, 1280, 3), 90, np.uint8), np.zeros((720, 1280, 3), np.uint8)

        class Capture:
            def __init__(self, source):
                opened.append(source.camera_id)
                self.reads = 0

            def isOpened(self):
                if shy["main"]:
                    shy["main"] -= 1
                    return False
                return True

            def read(self):
                self.reads += 1
                time.sleep(0.005)
                return (False, None) if self.reads < 3 else (True, dark if self.reads < 6 else light)

            def release(self):
                pass

        class Cameras(eyes.RealCameras):
            def _sources(self):
                listed.append(1)
                return types.SimpleNamespace(OpenCvDirectShowCamera=Capture), {path: types.SimpleNamespace(camera_id=n) for n, _, path in eyes.video_devices(LISTING)}

        cameras = Cameras({"main": "@pnp_main", "left": "@pnp_left", "right": "@gone"})
        self.addCleanup(cameras.close)
        cameras.refresh()
        self.assertEqual([cameras.scan(one) for one in ("main", "left", "right")], [True, True, False])
        self.assertEqual((opened, len(listed)), ([2, 3], 1), "三台共用同一份編號")
        # 一次只開一台：另一台停在最後一張
        self.assertEqual((cameras.awake("main"), cameras.awake("left")), (False, False), "找右鏡頭時，前兩台先關")
        self.assertIsNotNone(cameras.latest("main"))
        self.assertIsNotNone(cameras.grab("main"))
        self.assertEqual((cameras.awake("main"), cameras.awake("left"), cameras.view("right")), (True, False, False))
        cameras.lend_main()
        self.assertEqual((cameras.open, cameras.view("main"), cameras.grab("main")), ({}, False, None), "借出去就不能再開")
        self.assertTrue(cameras.view("left"))
        shy["main"] = 2  # 剛放開，前兩次開不起來
        self.assertTrue(cameras.take_main_back())
        self.assertEqual((cameras.index["main"], len(listed)), (2, 1))
        self.assertGreater(cameras.grab("main").mean(), -1)


class Side(unittest.TestCase):
    def test_side(self):
        """左右微調：右臂、左臂都往 Y＋ 移；沒調就和 08 一樣；太靠近底座就不移。"""
        for slope, middle in (((1.037, 0.0142), (137.1, 71.2)), ((-0.973, -0.0247), (203.4, 78.0))):
            worker = object.__new__(dynamic.Worker)
            worker.side, worker.lane_range = 0.0, {"L4": (0.0, 67.5)}
            worker.pts = {"align": True, "world_y_slope": slope, "min_reach_radius_mm": 137.0}
            worker._p = lambda lane, at=middle: {"x": at[0], "y": at[1], "world_y": 33.75}
            plain = worker.align_target("L4", 43.0)
            worker.side = 3.0
            got = worker.align_target("L4", 43.0)
            for k, want in enumerate((slope[0] * 3, slope[1] * 3, 3.0)):
                self.assertAlmostEqual(got[k] - plain[k], want, delta=0.02)
            worker.side = -200.0 if slope[0] > 0 else 200.0  # 會移到底座旁邊
            self.assertEqual(worker.align_target("L4", 43.0), (*plain[:3], True))


class Lines(unittest.TestCase):
    def test_lanes(self):
        """四道的線畫在換算出來的地方；沒要畫就不動。"""
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        matrix = [[0, 0.25, 100], [0.25, 0, 40], [0, 0, 1]]  # 往右 4 像素 1 mm 是 Y，往下是 X
        got = eyes.lane_lines(frame, matrix, {"L4": (50.0, 117.5), "L3": (117.5, 175.5)})
        self.assertFalse(frame.any())
        drawn = np.flatnonzero(got[300].any(axis=1)).tolist()
        self.assertTrue(all(any(abs(x - want) <= 2 for want in (40, 310, 542)) for x in drawn), drawn)
        self.assertTrue(all(any(abs(x - want) <= 1 for x in drawn) for want in (40, 310, 542)), drawn)
        self.assertTrue(got[0, 310].any() and got[719, 310].any(), "從上到下")


class RealPath(Base):
    """真設備才走的那幾段：設備換成模擬的，其餘照真的。"""

    def make(self):
        s = Service(self.folder.name, real=True)
        self.world = simworld.World()
        for arm in geo.ARMS:
            s.links[arm] = ArmLink(arm, simworld.PORT_OF[arm], lambda name: simworld.SimSerial(self.world, name), s.tell)
        s.cameras = eyes.SimCameras(self.world, simworld.Painter(os.path.join(HERE, "assets")))
        return s

    def test_tool_length(self):
        """真的控制器：六軸全 0 時報 Z＝230.7。"""
        self.assertAlmostEqual(geo.tip_of([0] * 6)["z"], 230.72, delta=0.3)

    def test_floor(self):
        s = self.s
        self.connect()
        self.assertIsNone(s.world)
        config = s.store.original_config()
        go = lambda arm, lane, high, **more: s.call("goWorld", {"arm": arm, "world": [geo.BASE[arm]["pickX"], sum(geo.LANES[lane][1:]) / 2], "height": high, "speed": 50, "confirmed": True, **more})
        for arm, lane in (("right", "L3"), ("left", "L2")):
            belt = config["arms"][arm]["lanes"][lane]["belt_z"]
            for wrong in (-40, 0, 4, 250):
                self.assertEqual(go(arm, lane, wrong)["failures"][0]["code"], "out-of-range", wrong)
            got = go(arm, lane, 10)
            self.assertTrue(got["ok"], got)
            self.assertAlmostEqual(s.links[arm].xyz["z"], belt + 10, delta=0.3)
            # 一般手動（不帶 zone）也不能壓到皮帶
            for zone in (None, "belt"):
                here = s.links[arm].xyz
                low = 0
                while (got := s.call("jog", {"arm": arm, "dir": "-Z", "step": 2, "speed": 50, "confirmed": True, "zone": zone}))["ok"]:
                    low += 1
                    self.assertLess(low, 20)
                self.assertIn(got["failures"][0]["code"], ("touching", "out-of-range"))
                self.assertGreaterEqual(s.links[arm].xyz["z"], belt - 0.31, (arm, zone))
                self.no("not-confirmed", "jog", arm=arm, dir="-Z", step=1, speed=50, paper=True)
                self.no("out-of-range", "jog", arm=arm, dir="-Z", step=2, speed=50, confirmed=True, paper=True)
                self.no("out-of-range", "jog", arm=arm, dir="+Z", step=-1, speed=50, confirmed=True)
                self.ok("jog", arm=arm, dir="+Z", step=10, speed=50, confirmed=True, zone="belt")
                del here
            here = s.links[arm].xyz
            self.no("touching" if belt > 34 else "out-of-range", "moveTo", arm=arm, xyz={**here, "z": 31 if belt > 34 else 15}, speed=50, confirmed=True)
        # 每一次都沒低過皮帶：控制器收到的 Z
        for arm in geo.ARMS:
            lowest = min(one["belt_z"] for one in config["arms"][arm]["lanes"].values())
            sent = [float(word[1:]) for line in self.world.arms[arm].log if line.startswith("M20") for word in line.split() if word[0] == "Z"]
            self.assertGreaterEqual(min(sent), lowest - 0.31)

    def test_joint_arc_is_checked(self):
        """六軸一起轉：起點、終點都夠高，中間卻會往下掃的，要退回。"""
        s = self.s
        self.connect()
        low, rng, found = geo.LIMITS["right"]["z"][0], random.Random(2), None
        for _ in range(20000):
            a, b = ([rng.uniform(-90, 90), rng.uniform(-30, 68), rng.uniform(-110, 58), rng.uniform(-90, 90), rng.uniform(-150, 25), 0] for _ in range(2))
            ends = [geo.tip_of(p)["z"] for p in (a, b)]
            middle = min(geo.tip_of([x + (y - x) * k / 10 for x, y in zip(a, b)])["z"] for k in range(1, 10))
            if min(ends) > low + 3 and max(ends) < 240 and middle < low - 3 and all(geo.reachable(p) for p in (a, b)):
                found = (a, b)
                break
        self.assertIsNotNone(found)
        s.links["right"].joints_to(found[0], 6000, "測試")
        got = s.call("movePose", {"arm": "right", "pose": found[1], "speed": 50, "confirmed": True})
        self.assertFalse(got["ok"])
        self.assertIn(got["failures"][0]["code"], ("out-of-range", "touching"))

    def test_zero_is_fixed(self):
        """量到的鐵邊再怎麼變，0 點都不動。"""
        store = self.s.store
        self.assertEqual(store.rail, 50.0)
        measured = {"edge": {"near": 54, "far": 354}, "lanes": {lane: list(one[1:]) for lane, one in geo.LANES.items()}}
        now = progress()
        now["groups"][1]["stages"] = {"camera": row(data=measured)}
        store.save_progress(now)
        self.assertEqual((store.rail, store.shift()), (50.0, 50.0))
        # 原本那組自己的數字不變：寫回去的四道和 D 槽那份一樣
        config, old = store.draft(24.46, {"right": 2.1, "left": 2.6}), store.original_config()
        self.assertEqual([one["y_min_mm"] for one in config["lanes"]], [one["y_min_mm"] for one in old["lanes"]])
        self.assertEqual(store.cameras()["devices"][files.CAMERA_ID["main"]], files.read_json(store.original / "cameras.json")["devices"][files.CAMERA_ID["main"]])

    def test_real_config_keeps_the_rest(self):
        """真設定：只換量到的欄位；定速的兩個開關關掉，會列在要確認的欄位裡。"""
        store = self.s.store
        store.save_progress(progress())
        rows = {one["field"]: one["to"] for one in store.changes(store.draft(24.46, {"right": 2.1, "left": 2.6}))}
        self.assertEqual((rows["timing.use_item_speed"], rows["timing.item_speed_weight"], rows["belt.speed_tolerance_ratio"]), (False, 0.0, files.NEVER_SKIP))
        self.assertFalse([one for one in rows if one.startswith("cameras.")], rows)
        for name in ("sim.fault", "sim.place", "sim.drop"):
            self.no("unknown", name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
