"""「載入測過的」：後端認得「用原本那組」的記號，算出來和直接用原本那組一樣；寫壞的、沒核對的都不放行。只用模擬與暫存資料夾。約 20 秒。"""
import copy
import math
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [HERE, os.path.dirname(os.path.abspath(__file__))]
import geo  # noqa: E402
import store as files  # noqa: E402
from test_rules import Base, progress, row  # noqa: E402

LEAD, MARK = {"right": 1.2, "left": 1.4}, {"source": "original"}
LANES = {lane: list(one[1:]) for lane, one in geo.LANES.items()}
ARMS, CAMERAS = {arm: MARK for arm in geo.ARMS}, {camera: MARK for camera in geo.CAMERAS}
edge = lambda near: {"edge": {"near": near, "far": near + 300, "total": near + 312, "from": "rail", "zero": "inner"}}


def loaded(camera, arm, status="passed", origin="rail", source="original", **stages):
    """new-2：第 3、4 關是載入來的。載入時數字在 last，核對過才搬到 data。"""
    known = progress()["stages"]["timing"]["data"]
    put = lambda data: row(status, data) if status == "passed" else {**row(status, data), "data": None}
    made = progress(camera=put(camera), arm=put(arm), vision=put(None), timing=put(known), dynamic=row("todo", last=False), **stages)
    made["groups"][0]["stages"] = {stage: one for stage, one in progress()["stages"].items() if stage != "connect"}
    made["groups"].append({"id": "new-2", "name": "新的 2", "origin": origin, "verified": False, "from": source, "stages": None})
    return {**made, "group": "new-2"}


def switch(now, group):
    """換到別組：現在這組收好。"""
    now = copy.deepcopy(now)
    part = {stage: one for stage, one in now["stages"].items() if stage != "connect"}
    for one in now["groups"]:
        if one["id"] == now["group"]:
            one["stages"] = part
        elif one["id"] == group:
            now["stages"], one["stages"] = {"connect": now["stages"]["connect"], **one["stages"]}, None
    return {**now, "group": group}


def switch_from_original(store):
    """另開一組，來源是原本那組。"""
    now = copy.deepcopy(store.progress)
    now["groups"].append({"id": "new-9", "name": "新的 9", "origin": "rail", "verified": False, "from": "original", "stages": None})
    now["group"] = "new-9"
    store.save_progress(now)
    return store


def own_camera(store, camera):
    rows = [{"id": key, "pixel": list(geo.project(camera, *world)), "world": list(world)} for key, world in geo.CROSSES[camera].items()]
    got = geo.judge_camera(camera, [one for one in rows if one["id"] not in "AB"], [one for one in rows if one["id"] in "AB"])
    got["model"]["turn"] = geo.MOUNT[camera]
    store.prove(f"camera.{camera}", {"model": files.digest(got["model"])})
    return got


def own_arm(store, arm, off=1.5):
    """這次自己量的：故意和原本那組差一點，才分得出用的是哪一份。"""
    at = lambda world: [v + off for v in geo.apply_affine(geo.drawn_affine(arm), world)]
    points = [{"id": str(k + 1), "world": list(world), "arm": at(world)} for k, world in enumerate([(850, 130), (780, 125), (960, 75), (1010, 130)])]
    for one in points:
        store.prove(f"aim.{arm}.fit.{one['id']}", {"world": one["world"], "want": one["arm"], "here": [*one["arm"], 20]})
    for key in geo.CHECK_IDS:
        store.prove(f"aim.{arm}.check.{key}", {"world": [900, 100], "want": [200, 0], "here": [200.8, 0, 20]})
    heights = {lane: 21.0 for lane in geo.LANES if geo.LANE_ARM[lane] == arm}
    for lane, z in heights.items():
        store.prove(f"aim.{arm}.height.{lane}", {"world": [0, 0], "want": [0, 0], "here": [0, 0, z]})
    bins = {product: {"arm": at(geo.BINS[arm, product])} for product in geo.PRODUCTS}
    for product, one in bins.items():
        store.prove(f"aim.{arm}.bin.{product}", {"world": [0, 0], "want": one["arm"], "here": [*one["arm"], 90]})
    return {"points": points, "checks": [{"id": key, "error": 0.8} for key in geo.CHECK_IDS], "heights": heights, "pickX": geo.BASE[arm]["pickX"], "bins": bins}


class Marks(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.folder.cleanup)

    def store(self, real=False):
        return files.Store(self.folder.name, real)

    def near(self, a, b, gap=1e-6):
        """整包數字一個一個比。"""
        if isinstance(a, dict):
            self.assertEqual(set(a), set(b))
            return [self.near(a[key], b[key], gap) for key in a]
        if isinstance(a, (list, tuple)):
            self.assertEqual(len(a), len(b))
            return [self.near(x, y, gap) for x, y in zip(a, b)]
        self.assertAlmostEqual(a, b, delta=gap)

    def numbers(self, store):
        """從鐵邊量的每一種數字。"""
        lanes = store.lanes()
        return {"rail": store.rail, "lanes": lanes, "camera": {one: store.camera_matrix(one) for one in geo.CAMERAS}, "raw": {one: store.camera_matrix(one, raw=True) for one in geo.CAMERAS},
                "arm": {arm: store.arm_part(arm) for arm in geo.ARMS}, "surface": {lane: store.surface(geo.LANE_ARM[lane], sum(lanes[lane]) / 2) for lane in geo.LANES}}

    def written(self, store):
        """要寫給 08 的設定與鏡頭換算，把這一組的起點換回鐵邊再比。"""
        config, shift = store.draft(24.46, LEAD), store.shift()
        lens = lambda camera, pixel: (lambda at: [at[0], at[1] + shift])(geo.to_world(store.cameras()["devices"][files.CAMERA_ID[camera]]["homography"], pixel))
        arms = {}
        for arm in geo.ARMS:
            one, matrix = config["arms"][arm], files.affine_of(config, arm)
            arms[arm] = {"pickX": one["pick_x_mm"], "boxes": one["ng_boxes"], "go": [geo.apply_affine(matrix, (x, y - shift)) for x, y in ((800, 90), (1000, 300))],
                         "lanes": {lane: [spot["x"], spot["y"], spot["belt_z"], spot["world_y"] + shift] for lane, spot in one["lanes"].items()}}
        return {"arms": arms, "lanes": {one["id"]: [one["y_min_mm"] + shift, one["y_max_mm"] + shift] for one in config["lanes"]}, "lens": {camera: [lens(camera, at) for at in ((300, 300), (900, 500))] for camera in geo.CAMERAS}}

    def test_same_as_original(self):
        """1、6：載入原本，和直接切到原本那組算的一樣；鐵邊寬換成別的數也一樣。原本的檔案沒動過。"""
        for real in (False, True):
            store = self.store(real)
            before = store.check_original()
            for near, site in ((None, None), (62, None), (54.5, None), (None, 31.5)):
                for origin in ("rail", "belt"):
                    with self.subTest(real=real, near=near, site=site, origin=origin):
                        store.site = {"rail_to_belt_mm": site} if site else {}
                        for status in ("recheck", "passed"):
                            now = loaded({**(edge(near) if near else {}), **CAMERAS}, ARMS, status, origin)
                            store.save_progress(now)
                            self.assertEqual((store.rail, store.shift()), (geo.RAIL, geo.RAIL))
                            self.assertEqual(store.verify(), [])
                            mine, sent = self.numbers(store), self.written(store)
                            self.assertTrue(all(one["own"] for one in store.frames().values()))
                            store.save_progress(switch(now, "original"))
                            self.near(mine, self.numbers(store))
                            self.near(sent, self.written(store), 0.02)  # 設定檔只留 3 位、斜率 8 位
            store.save_progress(loaded(CAMERAS, ARMS))
            config = store.draft(24.46, LEAD)
            store.write(config, store.token(config))
            self.assertEqual(config["camera"]["homography_file"], str(store.root / "groups" / "new-2" / "cameras.json"))
            self.assertEqual(files.read_json(store.group_file("cameras.json")), store.cameras())
            self.assertEqual(store.check_original(), before)

    def test_mixed(self):
        """2：左邊用原本的、右邊這次自己量；兩邊各用各的。"""
        for origin in ("rail", "belt"):
            store = self.store()
            store.save_progress(loaded(CAMERAS, ARMS, origin=origin))
            base = self.numbers(store)
            mine, lens = own_arm(store, "right"), own_camera(store, "main")
            store.save_progress(loaded({**edge(50), "lanes": LANES, **CAMERAS, "main": lens}, {"left": MARK, "right": mine}, origin=origin))
            self.assertEqual(store.verify(), [])
            now, shift = self.numbers(store), store.shift()
            self.near(now["arm"]["left"], base["arm"]["left"])
            self.assertEqual((now["surface"]["L3"], now["surface"]["L2"]), (21.0, base["surface"]["L2"]))
            config = store.draft(24.46, LEAD)
            for arm, off in (("right", 1.5), ("left", 0)):  # 模擬的原本那組就是圖面上的位置
                want = [v + off for v in geo.apply_affine(geo.drawn_affine(arm), (900, 200))]
                self.near(geo.apply_affine(files.affine_of(config, arm), (900, 200 - shift)), want, 0.02)
            for camera in geo.CAMERAS:  # 自己量的、原本的，寫出去都要是原始畫面、這一組的起點
                at = geo.CROSSES[camera]["A"]
                pixel = geo.retwist(geo.project(camera, *at), geo.MOUNT[camera], 0)
                self.near(geo.to_world(store.cameras()["devices"][files.CAMERA_ID[camera]]["homography"], pixel), [at[0], at[1] - shift], 0.01)

    def test_bad_marks(self):
        """2：記號寫成別的字、夾帶數字，都不採用，寫設定前也抓得到。"""
        store = self.store()
        lens, mine = own_camera(store, "left"), own_arm(store, "left")
        for bad in ({"source": "new-1"}, {"source": "Original"}, {"source": None}, {"source": "original", "pickX": 840}, "original"):
            store.save_progress(loaded({**CAMERAS, "left": bad}, {**ARMS, "left": bad}))
            self.assertEqual(store.verify(), ["camera.left", "arm.left"], bad)
        store.save_progress(loaded({**CAMERAS, "left": {**lens, **MARK}}, {**ARMS, "left": {**mine, **MARK, "heights": {"L2": 5, "L1": 5}}}))
        self.assertEqual(store.verify(), ["camera.left", "arm.left"])
        self.assertIsNone(store.camera_matrix("left"))
        self.assertIsNone(store.arm_part("left")["matrix"])
        self.assertFalse(store.frames()["left"]["own"])
        self.assertNotEqual(store.surface("left", 266), 5)
        with self.assertRaises(geo.Refused):
            store.draft(24.46, LEAD)

    def test_only_edge(self):
        """3：只有鐵邊（或加四道）不算校正過。"""
        store = self.store()
        for data in (edge(54), {**edge(54), "lanes": LANES}):
            for status in ("todo", "recheck", "passed"):
                store.save_progress(loaded(data, ARMS, status))
                self.assertEqual([store.camera_matrix(one) for one in geo.CAMERAS], [None] * 3)
                self.assertEqual([one for one in store.verify() if one != "camera.lanes"], [f"camera.{one}" for one in geo.CAMERAS])
                self.assertEqual("camera.lanes" in store.verify(), "lanes" not in data)

    def test_redo_part(self):
        """只重做沒過的那一支：留著的記號還能用，要重做的那一支不能用舊的，也還不能啟動。"""
        store = self.store()
        now = loaded(CAMERAS, ARMS)
        now["stages"]["arm"] = {**now["stages"]["arm"], "status": "todo", "data": {"left": MARK}}
        now["stages"]["camera"] = {**now["stages"]["camera"], "status": "todo", "data": {"main": MARK}}
        store.save_progress(now)
        store.usable("left")
        self.assertIsNotNone(store.camera_matrix("main"))
        self.assertEqual((store.camera_matrix("left"), store.arm_part("right")["matrix"]), (None, None))
        with self.assertRaises(geo.Refused):
            store.usable("right")
        self.assertEqual(store.verify(), ["camera.left", "camera.right", "arm.right"])
        self.assertFalse(store.passed("dynamic"))

    def test_model(self):
        """4：選過的模型在來源組、別組找得到就用；都沒有就退回，不換成預設的。"""
        store = self.store()

        def choose(model, source=None):
            now = loaded(CAMERAS, ARMS, source=source)
            now["stages"]["vision"] = {**row("recheck", {"model": model} if model else None), "data": None}
            store.save_progress(now)
        usual = str(files.PICKING / "best (9).pt")
        for model in (None, "best (9)"):
            choose(model)
            self.assertEqual(store.model(), usual)
        choose("另一個")
        with self.assertRaises(geo.Refused) as no:
            store.model()
        self.assertEqual(no.exception.code, "not-calibrated")
        with self.assertRaises(geo.Refused):
            store.draft(24.46, LEAD)
        store.proof = {"new-7": {"model": {"id": "另一個", "path": "C:/m/另一個.pt"}}, "new-2": {"model": {"id": "試過的", "path": "C:/m/試過的.pt"}}}
        self.assertEqual(store.model(), "C:/m/另一個.pt")
        self.assertEqual(store.draft(24.46, LEAD)["vision"]["model_path"], "C:/m/另一個.pt")

    def test_old_records(self):
        """來源組重量後，載入過舊數字的組還對得上；「原本」不會拿到別組調過的信心值。"""
        store = self.store()
        now = loaded(None, None, status="recheck")
        store.save_progress(now)
        for x in (4.0, 1.0):  # 4.0 是移動途中，1.0 是對準後存的
            store.prove("aim.left.fit.1", {"here": [x, 2.0, 3.0], "world": [5, 6]})
        done = copy.deepcopy(now)
        done["stages"]["arm"]["status"] = "passed"
        store.save_progress(done)
        store.prove("aim.left.fit.1", {"here": [9.0, 9.0, 3.0], "world": [5, 6]})
        for x in (1.0, 9.0):
            self.assertTrue(store.proven_any("aim.left.fit.1", lambda got: got["here"][0] == x))
        self.assertFalse(store.proven_any("aim.left.fit.1", lambda got: got["here"][0] == 4.0), "途中的位置不算量過")
        store.prove("tune", {"mark": 1})
        self.assertIsNone(switch_from_original(store).proven("tune"))

    def test_later(self):
        """重開後端、換組再回來、複製一組、還原設定之後，數字都一樣。"""
        store = self.store()
        mine = own_arm(store, "right")
        now = loaded({**edge(62), **CAMERAS}, {"left": MARK, "right": mine})
        store.save_progress(now)
        want = self.numbers(store)
        for right in (1.2, 1.5):  # 寫兩次，才有上一份可以還原
            config = store.draft(24.46, {**LEAD, "right": right})
            store.write(config, store.token(config))
        self.near(self.numbers(self.store()), want)
        store.save_progress(switch(now, "original"))
        store.save_progress(switch(store.progress, "new-2"))
        self.near(self.numbers(store), want)
        source, rows = store.last_kept()
        store.restore(files.digest([source.name, rows])[:24])
        self.near(self.numbers(store), want)
        self.assertEqual(store.verify(), [])
        fork = copy.deepcopy(now)
        fork["groups"][-1]["stages"] = {stage: one for stage, one in fork["stages"].items() if stage != "connect"}
        fork["groups"].append({"id": "new-3", "name": "新的 3", "origin": "rail", "verified": False, "from": "new-2", "stages": None})
        store.save_progress({**fork, "group": "new-3"})
        self.near(self.numbers(store), want)
        self.assertEqual(store.verify(), [])


class Start(Base):
    def test_must_be_checked(self):
        """5：載入後還沒核對（recheck）、只重做一部分（todo），動態都不能啟動；核對過才輪到確認設定。"""
        s, store = self.s, self.s.store
        self.connect()
        ask = {"mode": "check", "belt": 24.46, "lead": LEAD, "confirmed": True, "calibrated": True}
        store.save_progress(loaded(CAMERAS, ARMS, "recheck"))
        self.no("not-calibrated", "startDynamic", **ask)
        for stage in ("manual", "camera", "arm", "vision", "timing"):
            for status in ("recheck", "todo"):
                now = loaded(CAMERAS, ARMS)
                now["stages"][stage]["status"] = status
                store.save_progress(now)
                self.no("not-calibrated", "startDynamic", **ask)
        now = loaded(CAMERAS, ARMS)
        now["stages"]["arm"]["data"] = {**ARMS, "left": {"source": "new-1"}}
        store.save_progress(now)
        self.assertEqual(self.no("mismatch", "startDynamic", **ask)["what"], ["arm.left"])
        now = loaded(CAMERAS, ARMS)
        now["stages"]["vision"]["data"] = {"model": "沒有這個"}
        store.save_progress(now)
        self.no("not-calibrated", "startDynamic", **ask)
        self.assertNotIn(True, [one["now"] for one in self.ok("listModels")["models"]], "找不到選過的，還是列得出來可以重選")
        store.save_progress(loaded(CAMERAS, ARMS))
        self.assertFalse(self.no("config-confirm", "startDynamic", **ask)["copy"])
        self.assertIsNone(s.run)

    def test_quick_check(self):
        """快速核對：有記號的走到原本那組的位置；核對自己量的那一支，不能蓋掉原來量的紀錄。"""
        s, store = self.s, self.s.store
        self.connect()
        mine = own_arm(store, "right")
        store.save_progress(loaded(CAMERAS, {"left": MARK, "right": mine}, "recheck"))
        go = {"height": 15, "saved": True, "cross": "check.A", "speed": 50, "confirmed": True}
        want = self.ok("goWorld", arm="left", world=[980, 265], points=None, **go)["want"]
        self.assertLess(math.dist(want, geo.apply_affine(geo.drawn_affine("left"), (980, 265))), 0.01)
        kept = copy.deepcopy(store.proof)
        self.ok("goWorld", arm="right", world=[900, 110], points=mine["points"], **go)
        self.ok("jog", arm="right", dir="+X", step=2.5, speed=50, confirmed=True, zone="belt")
        self.assertEqual(store.proof, kept)
        self.assertEqual(store.verify(), [])
        self.ok("goWorld", arm="right", world=[900, 110], points=mine["points"], **{**go, "saved": False})
        self.assertNotEqual(store.proof, kept, "真的在量的時候照樣要記")
        spot = s._crosses("left")["A"]
        shot = self.ok("freezeCamera", camera="left")["shot"]["id"]
        got = self.ok("checkCamera", camera="left", shot=shot, calibration=None, point={"id": "A", "pixel": list(geo.project("left", *spot)), "world": list(spot)})["result"]
        self.assertTrue(got["pass"], got)


if __name__ == "__main__":
    unittest.main()
