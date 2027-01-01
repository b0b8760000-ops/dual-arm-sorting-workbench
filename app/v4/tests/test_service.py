"""整套後端照八關走一次（模擬設備、真的辨識模型、真的 08 程式），再試各種失敗。約 12 分鐘。
資料都放在暫存資料夾，不碰 v4_data。"""
import copy
import math
import os
import random
import shutil
import statistics
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import geo  # noqa: E402
import store as files  # noqa: E402
from service import Service  # noqa: E402

YES = {"program": True, "camera": True, "people": True, "estop": True}
FIT = {"right": {"1": (850, 150), "2": (780, 145), "3": (960, 95), "4": (1010, 150), "5": (860, 85)}, "left": {"1": (980, 250), "2": (1060, 255), "3": (890, 255), "4": (960, 320), "5": (1050, 315)}}
CHECK = {"right": {"A": (840, 115), "B": (960, 145)}, "left": {"A": (993, 300), "B": (920, 260)}}
blank = lambda **more: {"status": "todo", "last": None, "steps": {}, "data": None, **more}
passed = lambda data=None: {"status": "passed", "last": {"result": "通過", "at": 1, "data": data}, "steps": {}, "data": data}


def say(*words):
    print(f"   {time.strftime('%H:%M:%S')}", *words, flush=True)


def as_web(value):
    """像網頁存檔那樣：60.0 變 60。"""
    if isinstance(value, dict):
        return {k: as_web(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [as_web(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


class Eight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.again = os.environ.get("V4_TEST_AGAIN")  # 上次測試留下的資料夾：前面的跳過，從 V4_TEST_FROM 那一關接著測
        cls.folder = cls.again or tempfile.mkdtemp(prefix="v4-test-")
        print("資料：", cls.folder, flush=True)
        cls.s = Service(cls.folder)
        cls.before = cls.s.store.check_original()
        cls.progress = {"version": 4, "current": "connect", "session": None, "group": "new-1", "stages": {stage: blank() for stage in files.STAGES},
                        "groups": [{"id": "original", "name": "原本", "origin": "belt", "verified": True, "stages": {}}, {"id": "new-1", "name": "新的 1", "origin": "rail", "verified": False, "stages": None}]}
        if cls.again:
            cls.progress = copy.deepcopy(cls.s.store.progress)
            if int(os.environ.get("V4_TEST_FROM", 6)) <= 8:
                shutil.rmtree(os.path.join(cls.folder, "sim", "groups", "new-1"), ignore_errors=True)
            cls.s.store.proof["new-1"].pop("confirmed", None)

    def setUp(self):
        if self.again and self._testMethodName[:6] in [f"test_{k}" for k in range(2, int(os.environ.get("V4_TEST_FROM", 6)))]:
            self.skipTest("接著上次")

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def ok(self, name, **args):
        got = self.s.call(name, args)
        self.assertTrue(got["ok"], (name, args, got))
        return got

    def no(self, code, name, **args):
        before = {arm: (link.commands, list(link.pose)) for arm, link in self.s.links.items()}
        got = self.s.call(name, args)
        self.assertFalse(got["ok"], (name, args, got))
        self.assertEqual(got["failures"][0]["code"], code, (name, got))
        self.assertEqual({arm: link.commands for arm, link in self.s.links.items()}, {arm: row[0] for arm, row in before.items()}, "被退回時手臂不能動")
        return got["failures"][0]

    def save(self, stage, data=None):
        self.progress["stages"][stage] = passed(data)
        self.s.store.save_progress(as_web(copy.deepcopy(self.progress)))

    def connect(self):
        self.ok("claim", checks=YES)
        self.ok("scanCameras")
        self.ok("connectArms", ids=["right", "left"])
        self.ok("homeArms", ids=["right", "left"], confirmed=True)
        self.ok("verifyConnection")

    # ---- 照順序 ----
    def test_1_connect(self):
        s = self.s
        self.no("not-confirmed", "claim", checks={**YES, "estop": 1})
        self.no("not-ready", "scanCameras")
        self.no("not-ready", "jog", arm="right", dir="+X", step=5, speed=20, confirmed=True)
        self.ok("claim", checks=YES)
        self.ok("sim.fault", key="camera.left")
        got = s.call("scanCameras", {})
        self.assertEqual(got["failures"], [{"device": "camera.left", "code": "camera-missing"}])
        self.ok("sim.fault", key="camera.left", on=False)
        self.ok("sim.fault", key="link.left")
        self.ok("scanCameras")
        got = s.call("connectArms", {"ids": ["right", "left"]})
        self.assertEqual(got["failures"], [{"device": "arm.left", "code": "arm-unreachable"}])
        self.ok("sim.fault", key="link.left", on=False)
        self.ok("connectArms", ids=["left"])
        self.ok("sim.fault", key="home.right")
        self.assertEqual(s.call("homeArms", {"confirmed": True})["failures"][0], {"device": "arm.right", "code": "home-failed"})
        self.assertEqual(s.links["left"].home, "no", "右臂沒回到，左臂不能動")
        self.connect()
        self.save("connect")

    def test_2_manual(self):
        s, jog = self.s, {"arm": "right", "dir": "+X", "step": 5, "speed": 20}
        self.no("not-confirmed", "jog", **jog)
        self.no("not-confirmed", "jog", **jog, confirmed="yes")
        for arm in geo.ARMS:
            self.no("out-of-range", "moveTo", arm=arm, xyz={"x": 300, "y": 0, "z": 150}, speed=20, confirmed=True)
            self.no("out-of-range", "jogJoint", arm=arm, joint=1, step=-20.1, speed=20, confirmed=True)
            self.no("out-of-range", "movePose", arm=arm, pose=[170, 0, 0, 0, 0, 0], speed=20, confirmed=True)
        self.no("not-number", "moveTo", arm="right", xyz={"x": float("nan"), "y": 0, "z": 150}, speed=20, confirmed=True)
        self.no("not-number", "jog", **{**jog, "step": True}, confirmed=True)
        self.no("out-of-range", "jog", **{**jog, "speed": 101}, confirmed=True)
        self.no("bad-request", "jog", **{**jog, "dir": "X"}, confirmed=True)
        self.no("bad-request", "jog", arm="right", confirmed=True)
        got = self.ok("jog", **jog, confirmed=True)
        self.assertAlmostEqual(got["after"]["x"] - got["before"]["x"], 5, delta=0.1)
        # 連按：同時送 6 個，只有一個會動
        at, count, answers = dict(s.links["right"].xyz), s.links["right"].commands, []
        presses = [threading.Thread(target=lambda: answers.append(s.call("jog", {**jog, "dir": "-X", "confirmed": True}))) for _ in range(6)]
        [one.start() for one in presses]
        [one.join() for one in presses]
        self.assertEqual(sum(one["ok"] for one in answers), 1)
        self.assertEqual({one["failures"][0]["code"] for one in answers if not one["ok"]}, {"busy"})
        self.assertEqual(s.links["right"].commands, count + 1)
        self.assertAlmostEqual(at["x"] - s.links["right"].xyz["x"], 5, delta=0.1)
        for action in ("on", "blow", "off"):
            self.ok("suction", arm="left", action=action, confirmed=True)
        # 走到一半報警、走不動、斷線：回得來，後端還活著
        for fault in ("alarm", "move"):
            s.world.arms["left"].fault = fault
            got = s.call("jog", {**jog, "arm": "left", "step": 20, "confirmed": True})
            self.assertEqual(got["failures"][0]["code"], "move-failed", fault)
            self.no("not-ready", "jog", **{**jog, "arm": "left"}, confirmed=True)
            s.links["left"].blow("off")  # 報警後才送的指令會留下錯誤回覆，不能影響回原點
            self.ok("homeArms", ids=["left"], confirmed=True)
        s.world.arms["left"].plugged = False
        time.sleep(3)
        self.assertEqual(s.links["left"].link, "lost")
        s.world.arms["left"].plugged = True
        self.connect()
        self.save("manual", {"directions": {}})

    def test_3_camera(self):
        rng, s = random.Random(7), self.s
        self.ok("sim.fault", key="photo.main")
        self.no("no-cross", "freezeCamera", camera="main")

        def go(camera, skew=False):
            if skew:
                self.ok("sim.fault", key=f"paper.{camera}")
            shot = self.ok("freezeCamera", camera=camera)["shot"]["id"]
            rows = {}
            for key, world in geo.CROSSES[camera].items():
                off = s.paper.get(f"camera.{camera}.{key}", (0, 0))  # 人點的是紙上真的十字
                at = geo.project(camera, world[0] + off[0], world[1] + off[1])
                got = self.ok("refinePoint", camera=camera, shot=shot, pixel=[at[0] + rng.uniform(-6, 6), at[1] + rng.uniform(-6, 6)])
                self.assertTrue(got["found"], (camera, key))
                rows[key] = {"id": key, "pixel": got["pixel"], "world": list(world)}
            return [rows[k] for k in "123456"], [rows[k] for k in "AB"]
        points, checks = go("main", skew=True)
        bad = self.ok("solveCamera", camera="main", points=points, checks=checks)["result"]
        self.assertFalse(bad["pass"])
        self.assertEqual(bad["blame"]["id"], "4")
        self.assertIsNone(s.store.proven("camera.main"), "沒過就不能留成合格的紀錄")
        data = {"edge": {"near": 62, "far": 362, "total": 374, "from": "rail", "zero": "inner"}, "lanes": {lane: list(row[1:]) for lane, row in geo.LANES.items()}}
        for camera in geo.CAMERAS:
            points, checks = go(camera)
            self.no("bad-request", "solveCamera", camera=camera, points=points[:5], checks=checks)
            got = self.ok("solveCamera", camera=camera, points=points, checks=checks)["result"]
            self.assertTrue(got["pass"])
            say(camera, "核對點誤差", [round(one["error"], 2) for one in got["checks"]])
            data[camera] = got
        self.save("camera", data)

    def aim(self, arm, world, truth, **more):
        """照十字慢慢移過去對準（人看著吸盤移）。"""
        got = self.ok("goWorld", arm=arm, world=world, speed=50, confirmed=True, **more)
        zone = more.get("zone", "belt")
        for _ in range(3):
            here = self.s.links[arm].xyz
            for axis, want in zip("xy", truth):
                gap = want - self.s.links[arm].xyz[axis]
                if abs(gap) >= 0.1:
                    self.ok("jog", arm=arm, dir=("+" if gap > 0 else "-") + axis.upper(), step=min(20, round(abs(gap), 1)), speed=50, confirmed=True, zone=zone)
            del here
        return got["want"], [self.s.links[arm].xyz[a] for a in "xyz"]

    def test_4_arm(self):
        s, data = self.s, {}
        for arm in geo.ARMS:
            true, points = geo.drawn_affine(arm), []
            for key, world in FIT[arm].items():
                paper = [a + b for a, b in zip(world, [0.3, -0.2])]
                _, here = self.aim(arm, list(world), geo.apply_affine(true, paper), height=15, points=points, cross=f"fit.{key}")
                points.append({"id": key, "world": list(world), "arm": here[:2]})
            result = self.ok("solveArm", arm=arm, points=points)["result"]
            self.assertTrue(result["pass"], result)
            checks = []
            for key, world in CHECK[arm].items():
                want, here = self.aim(arm, list(world), geo.apply_affine(true, world), height=15, points=points, cross=f"check.{key}")
                checks.append({"id": key, "error": math.dist(want, here[:2])})
            say(arm, "核對點誤差", [round(one["error"], 2) for one in checks])
            heights = {}
            for lane in (one for one in geo.LANES if geo.LANE_ARM[one] == arm):
                middle = sum(geo.LANES[lane][1:]) / 2
                self.ok("goWorld", arm=arm, world=[geo.BASE[arm]["pickX"], middle], height=10, points=points, lane=lane, speed=50, confirmed=True)
                for _ in range(80):
                    feel = self.ok("sim.feel", arm=arm, lane=lane)["feel"]
                    if feel == "snug":
                        break
                    self.ok("jog", arm=arm, dir="-Z" if feel == "loose" else "+Z", step=1 if feel == "loose" else 0.2, speed=50, confirmed=True, zone="belt", paper=True)
                heights[lane] = round(s.links[arm].xyz["z"], 1)
                low = 0
                while (got := s.call("jog", {"arm": arm, "dir": "-Z", "step": 1, "speed": 50, "confirmed": True, "zone": "belt", "paper": True}))["ok"]:
                    low += 1
                self.assertEqual(got["failures"][0]["code"], "touching")
                self.assertLess(low, 3)
                self.ok("jog", arm=arm, dir="+Z", step=max(0.1, round(heights[lane] - s.links[arm].xyz["z"], 1)), speed=50, confirmed=True, zone="belt")
                heights[lane] = round(s.links[arm].xyz["z"], 1)
            bins = {}
            for product in geo.PRODUCTS:
                world = geo.BINS[arm, product]
                _, here = self.aim(arm, list(world), geo.apply_affine(true, world), height=95, points=points, zone="bin")
                bins[product] = {"arm": here[:2], "world": list(world)}
            data[arm] = {"points": points, "errors": result["points"], "limit": 2, "checks": checks, "heights": heights, "pickX": geo.BASE[arm]["pickX"], "bins": bins}
            say(arm, "高度", heights)
        self.save("arm", data)
        self.assertEqual(s.store.verify(), [])
        # 畫面送來的數字被改過，後端認得出來
        fake = copy.deepcopy(self.progress)
        fake["stages"]["arm"]["data"]["right"]["heights"]["L3"] -= 1
        fake["stages"]["camera"]["data"]["main"]["model"]["h"][0] *= 1.001
        s.store.save_progress(fake)
        self.assertEqual(set(s.store.verify()), {"camera.main", "arm.right.height.L3"})
        s.store.save_progress(copy.deepcopy(self.progress))

    def test_5_static(self):
        self.no("not-found", "pickOnce", arm="right", item={"lane": "L3", "product": "tape", "x": 840, "y": 146}, speed=20, confirmed=True)
        self.ok("sim.fault", key="find")
        self.no("not-found", "findItem", arm="right", lane="L3", product="tape")
        for lane, product in (("L4", "tape"), ("L3", "eraser"), ("L2", "tape"), ("L1", "eraser")):
            arm = geo.LANE_ARM[lane]
            item = self.ok("findItem", arm=arm, lane=lane, product=product)["item"]
            true = self.s.world.still
            self.assertLess(math.dist((item["x"], item["y"]), (true["x"], true["y"])), 4)
            self.no("not-confirmed", "pickOnce", arm=arm, item=item, speed=50)
            self.ok("pickOnce", arm=arm, item=item, speed=50, confirmed=True)
            self.assertEqual(self.s.item["at"], "bin", (lane, product))
            self.assertAlmostEqual(max(map(abs, self.s.links[arm].pose)), 0, delta=0.6)
        self.progress["stages"]["static"] = blank(status="skipped")  # 這一關可以略過，後面照樣能做
        self.s.store.save_progress(copy.deepcopy(self.progress))

    def test_6_vision(self):
        models = self.ok("listModels")["models"]
        say([(one["id"], one["classes"], one["now"]) for one in models])
        self.no("model-broken", "useModel", id="沒有這個")
        short = [one for one in models if len(one["classes"]) < 3]
        if short:
            self.no("model-short", "useModel", id=short[0]["id"])
        self.ok("useModel", id="best (9)")
        for product, bad, lane, fault in (("tape", False, "L4", None), ("eraser", True, "L2", None), ("tape", True, "L1", None), ("eraser", False, "L3", "blur")):
            if fault:
                self.ok("sim.fault", key=fault)
            got = self.ok("judgeNext", expect={"product": product, "bad": bad, "lane": lane}, model="best (9)")
            self.assertEqual(got["verdict"], "unknown" if fault else "defect" if bad else "good", (product, bad, lane))
        self.save("vision", {"model": "best (9)"})

    def test_7_timing(self):
        self.ok("sim.fault", key="belt.none")
        self.no("no-eraser", "measureBelt")
        self.ok("sim.fault", key="sense.bias")
        self.assertAlmostEqual(self.ok("measureBelt")["speed"], 27.4, delta=0.5)  # 鏡頭測的只當參考，偏了也不擋
        self.ok("sim.fault", key="sense.bias", on=False)
        speeds = [self.ok("timeBelt", distance=1000, seconds=round(1000 / 24.9 + slip, 2))["trial"] for slip in (0.15, -0.2, 0.05)]  # 人按碼表會差一點
        say("帶速", speeds)
        belt = {"speed": round(statistics.median(one["speed"] for one in speeds), 2), "trials": [one["speed"] for one in speeds]}
        self.assertAlmostEqual(belt["speed"], 24.9, delta=0.4)
        arms = {}
        for arm in geo.ARMS:
            laps = [self.ok("timeArm", arm=arm, lane={"right": "L3", "left": "L2"}[arm], product="eraser", speed=50, confirmed=True)["trial"] for _ in range(2)]
            say(arm, laps)
            arms[arm] = {"descend": round(statistics.median(one["descend"] for one in laps), 2), "cycle": laps[0]["cycle"], "trials": [one["descend"] for one in laps]}
        self.assertGreater(self.s.links["left"].commands, 0)
        self.save("timing", {"belt": belt, "arms": arms})

    def start(self, **more):
        timing = self.progress["stages"]["timing"]["data"]
        args = {"mode": "check", "toBox": False, "live": False, "belt": timing["belt"]["speed"], "lead": {arm: timing["arms"][arm]["descend"] for arm in geo.ARMS}, "confirmed": True, "calibrated": True, **more}
        got = self.s.call("startDynamic", args)
        if not got["ok"] and got["failures"][0]["code"] == "config-confirm":
            say("要寫入", len(got["failures"][0]["changes"]), "欄", [one["field"] for one in got["failures"][0]["changes"]][:6])
            got = self.s.call("startDynamic", {**args, "write": got["failures"][0]["token"]})
        self.assertTrue(got["ok"], got)
        return got["run"]

    def wait(self, test, limit, what):
        until = time.time() + limit
        while time.time() < until:
            snap = self.s.read_show()
            if test(snap):
                return snap
            time.sleep(0.2)
        self.fail((what, self.s.read_show()))

    def test_8_dynamic(self):
        s, timing = self.s, self.progress["stages"]["timing"]["data"]
        base = {"mode": "check", "belt": timing["belt"]["speed"], "lead": {arm: 1.2 for arm in geo.ARMS}, "calibrated": True, "toBox": False}
        self.no("not-confirmed", "startDynamic", **base)
        self.no("not-calibrated", "startDynamic", **{**base, "calibrated": False}, confirmed=True)
        self.no("not-calibrated", "startDynamic", **{**base, "belt": 30}, confirmed=True)
        self.no("out-of-range", "startDynamic", **{**base, "lead": {"right": 9, "left": 1}}, confirmed=True)
        asked = self.no("config-confirm", "startDynamic", **base, confirmed=True)
        self.assertIsNone(s.store.group_file("config.json"), "沒確認就不能寫")
        self.assertTrue(any(one["field"] == "arms.right.lanes.L3.x" for one in asked["changes"]))
        self.no("config-confirm", "startDynamic", **{**base, "lead": {"right": 1.3, "left": 1.2}}, confirmed=True, write=asked["token"])  # 看過的和要寫的不一樣
        # 只看
        run = self.start()
        self.assertEqual(files.read_json(s.store.group_file("config.json"))["belt"]["speed_mm_s"], timing["belt"]["speed"])
        self.no("dynamic", "jog", arm="right", dir="+X", step=5, speed=20, confirmed=True)
        self.no("dynamic", "startDynamic", **base, confirmed=True)
        self.ok("sim.place", pieces=[{"lane": "L2", "product": "eraser", "bad": False}, {"lane": "L3", "product": "tape", "bad": True, "wait": 6}])
        snap = self.wait(lambda one: sum(one["counts"].values()) == 2, 60, "只看")
        self.assertEqual([(one["id"], one["lane"], one["product"], one["verdict"]) for one in snap["items"]], [(1, "L2", "eraser", "good"), (2, "L3", "tape", "defect")])
        self.assertIsNotNone(s.show_run.image(1))
        self.ok("endDynamic")
        self.assertEqual(s.read_show()["run"]["id"], run)
        self.assertIsNotNone(s.read_show()["run"]["endedAt"])
        # 早晚：第一次用下降時間，量出差幾 mm 再調
        lead = {arm: timing["arms"][arm]["descend"] for arm in geo.ARMS}
        for _ in range(2):
            self.start(mode="dry", lead=lead)
            self.ok("sim.place", pieces=[{"lane": "L3", "product": "eraser", "bad": True}, {"lane": "L2", "product": "eraser", "bad": True}])
            snap = self.wait(lambda one: sum(a["done"] + a["missed"] for a in one["arms"].values()) == 2, 80, "早晚")
            gaps = {one["arm"]: one["fake"]["gap"] for one in snap["items"]}
            say("提前量", lead, "過頭 mm", gaps, "帶速", [one["speed"] for one in snap["items"]])
            self.ok("endDynamic")
            lead = {arm: round(lead[arm] + gaps[arm] / timing["belt"]["speed"], 2) for arm in geo.ARMS}
        self.assertLess(max(map(abs, gaps.values())), 6)
        # 走到盒子：八種路線
        self.start(mode="dry", lead=lead, toBox=True)
        box = [("L4", "tape"), ("L2", "tape"), ("L3", "eraser"), ("L1", "eraser"), ("L4", "eraser"), ("L2", "eraser"), ("L3", "tape"), ("L1", "tape")]
        self.ok("sim.place", pieces=[{"lane": lane, "product": product, "bad": True, "wait": k * 12} for k, (lane, product) in enumerate(box)])  # 同一臂隔 24 秒：一圈 17.6＋換道 3＋對準＋提前量約 22 秒，11 秒一件剛好卡在邊上
        snap = self.wait(lambda one: sum(a["done"] + a["missed"] for a in one["arms"].values()) == 8, 200, "走到盒子")
        say("走到盒子", snap["arms"], snap["missed"], "一圈", [one["cycle"] for one in snap["items"]])
        self.assertEqual([snap["arms"][arm]["done"] for arm in geo.ARMS], [4, 4])
        self.assertEqual(sum(snap["boxes"].values()), 0, "空跑不算放盒")
        self.ok("endDynamic")
        self.assertTrue(all(s.store.proven("walked").get(arm) for arm in geo.ARMS))
        # 實吸、混放：皮帶真的定速，鏡頭測速忽高忽低 ±15%、固定偏高 10%，都不跳過，而且吸得到
        for sense, name in (("jitter", "忽高忽低"), ("bias", "固定偏高")):
            self.start(mode="mix", lead=lead, toBox=True, live=True)
            self.assertTrue(s.show_run.config["arms"]["right"]["stage1_dry_verified"])
            self.ok("sim.fault", key=f"sense.{sense}")
            self.ok("sim.place", pieces=[{"lane": "L3", "product": "tape", "bad": True}, {"lane": "L2", "product": "tape", "bad": True, "wait": 4}, {"lane": "L4", "product": "eraser", "bad": False, "wait": 9},
                                         {"lane": "L4", "product": "eraser", "bad": True, "wait": 22}, {"lane": "L1", "product": "eraser", "bad": True, "wait": 34}])  # 同一臂要隔「一圈＋換道 3 秒」，左臂約 22 秒
            snap = self.wait(lambda one: sum(a["done"] + a["missed"] for a in one["arms"].values()) == 4 and sum(one["counts"].values()) == 5, 150, name)
            say("一圈", [(one["id"], one["lane"], one["cycle"], one["lateMs"], one["reason"], [(step["name"], round(step["t"], 1)) for step in one["steps"]]) for one in snap["items"] if one["arm"]])
            say(f"測速{name}", [one["speed"] for one in snap["items"]], "過頭 mm", [one["fake"]["gap"] for one in snap["items"]], snap["arms"], snap["missed"])
            self.assertEqual((snap["missed"], [snap["arms"][arm]["done"] for arm in geo.ARMS]), ({}, [2, 2]))
            self.assertTrue(all(one["fake"]["held"] and abs(one["fake"]["gap"]) < 8 for one in snap["items"] if one["arm"]), "真的要吸得到")
            self.assertEqual(sum(snap["boxes"].values()), 4)
            if sense == "jitter":
                self.assertTrue(max(one["speed"] for one in snap["items"]) > 26 and min(one["speed"] for one in snap["items"]) < 24, "這次的測速真的有高有低")
            if sense == "bias":
                self.assertTrue(all(one["speed"] > 26 for one in snap["items"]), "這次的測速真的是偏的")
                break
            self.ok("endDynamic")
        self.ok("sim.fault", key="sense.bias", on=False)
        self.assertTrue(any("M3S1000" in one for one in s.world.arms["left"].log))
        # 一支手臂停了另一支照做、按結束先做完手上這件
        say("步驟", [(one["name"], round(one["t"], 1)) for one in snap["items"][1]["steps"]], "過頭", snap["items"][1]["fake"]["gap"])
        self.ok("sim.fault", key="line.arm.right")
        self.ok("sim.place", pieces=[{"lane": "L3", "product": "tape", "bad": True}, {"lane": "L2", "product": "eraser", "bad": True, "wait": 3}])
        self.wait(lambda one: any(a["id"] == 7 and any(step["name"] == "下降吸取" for step in a["steps"]) for a in one["items"]), 80, "左臂下降了")
        self.ok("endDynamic")
        snap = s.read_show()
        self.assertEqual([one["code"] for one in snap["issues"]], ["arm-stopped"])
        self.assertEqual(next(one for one in snap["items"] if one["id"] == 7)["result"], "done", "已經下去的那件要做完")
        self.assertEqual(s.links["right"].home, "fail")
        self.assertEqual(s.links["left"].home, "yes")
        self.ok("homeArms", ids=["right"], confirmed=True)
        # 只試右臂：左臂一個指令都不收。還在等的時候按結束：不下去，那件算沒攔到
        before = s.links["left"].commands
        self.start(mode="dry", lead=lead, arms=["right"])
        self.ok("sim.place", pieces=[{"lane": "L3", "product": "eraser", "bad": True}])
        self.wait(lambda one: any(step["name"] == "等待到達" for a in one["items"] for step in a["steps"]), 60, "右臂在等")
        self.ok("endDynamic")
        item = s.read_show()["items"][0]
        self.assertEqual((item["result"], item["reason"]), ("missed", "stopped"))
        self.assertNotIn("下降吸取", [step["name"] for step in item["steps"]])
        self.assertEqual(s.links["left"].commands, before)
        # 還在準備就按結束：取消，不會之後自己開始動
        box, args = {}, {"mode": "dry", "belt": timing["belt"]["speed"], "lead": lead, "toBox": False, "confirmed": True, "calibrated": True}
        going = threading.Thread(target=lambda: box.update(s.call("startDynamic", args)))
        going.start()
        time.sleep(2)
        self.ok("endDynamic")
        going.join(60)
        self.assertTrue(box.get("cancelled"), box)
        self.assertIsNone(s.run)

    def test_9_groups(self):
        s = self.s
        first = files.read_json(s.store.group_file("config.json"))
        # 換到原本那組：用的是它的數字，檔案不變；切回來還是自己的
        other = copy.deepcopy(self.progress)
        other["groups"][1]["stages"], other["group"] = {k: v for k, v in other["stages"].items() if k != "connect"}, "original"
        known = {"belt": {"speed": 24.46, "trials": []}, "arms": {arm: {"descend": 1.1, "cycle": 12, "trials": []} for arm in geo.ARMS}}
        other["stages"] = {stage: passed(known if stage == "timing" else None) for stage in files.STAGES}
        s.store.save_progress(other)
        self.assertEqual(s.store.verify(), [])
        got = self.no("config-confirm", "startDynamic", mode="check", belt=24.46, lead={"right": 1.2, "left": 1.4}, toBox=False, confirmed=True, calibrated=True)
        self.assertTrue(got["copy"])
        self.ok("startDynamic", mode="check", belt=24.46, lead={"right": 1.2, "left": 1.4}, toBox=False, confirmed=True, calibrated=True, write=got["token"])
        used = files.read_json(s.show_run.folder / "config.json")
        self.assertEqual((used["belt"]["speed_mm_s"], used["lanes"][0]["y_min_mm"], used["arms"]["right"]["lanes"]["L3"]["world_y"]), (24.46, 0.0, 96.5))
        self.ok("sim.place", pieces=[{"lane": "L4", "product": "tape", "bad": True}])
        self.assertEqual(self.wait(lambda one: sum(one["counts"].values()) == 1, 60, "原本那組")["items"][0]["lane"], "L4")
        self.ok("endDynamic")
        self.no("read-only", "restoreConfig")
        s.store.save_progress(copy.deepcopy(self.progress))
        self.assertEqual(files.read_json(s.store.group_file("config.json")), first)
        asked = self.no("config-confirm", "restoreConfig")
        self.assertEqual(files.read_json(s.store.group_file("config.json")), first)
        self.assertIn("arm", self.ok("restoreConfig", write=asked["token"])["stages"])
        self.assertNotEqual(files.read_json(s.store.group_file("config.json")), first)
        self.assertEqual(s.store.check_original(), self.before)
        # 辨識程式突然沒了：說得出來、收得掉
        self.start(lead={"right": 1.3, "left": 1.5})
        s.show_run.vision.child.kill()
        snap = self.wait(lambda one: one["run"]["endedAt"], 30, "辨識沒了")
        self.assertEqual([one["code"] for one in snap["issues"]], ["vision-stopped"])
        # 運轉到一半後端被關掉：重開後看得到「程式關掉了」，設備全部要重連
        self.start(lead={"right": 1.3, "left": 1.5})
        folder = s.show_run.folder
        snap = files.read_json(folder / "show.json")
        self.assertIsNone(snap["run"]["endedAt"])
        import dynamic
        copyof = folder.parent / "copy"
        copyof.mkdir()
        files.write_json(copyof / "show.json", snap)
        self.assertEqual(dynamic.closed_run(copyof)["issues"][-1]["code"], "closed")
        self.ok("endDynamic")


if __name__ == "__main__":
    unittest.main(verbosity=2, failfast=True)
