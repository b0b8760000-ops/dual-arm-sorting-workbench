"""右臂雙道：真的在模擬設備上跑。第 3、4 道各來一件，連著吸；運轉中換模式。約 6 分鐘。"""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [HERE, os.path.dirname(os.path.abspath(__file__))]
import dynamic  # noqa: E402
import geo  # noqa: E402
from test_load import ARMS, CAMERAS, loaded  # noqa: E402
from test_rules import Base  # noqa: E402

LEAD = {"right": 1.6, "left": 1.6}


class Pair(Base):
    def run_it(self, pieces, live, done, limit=110, **more):
        """開始 → 照時間放 → 等右臂處理完 done 件 → 結束。回傳那一包。"""
        s = self.s
        ask = {"mode": "live" if live else "dry", "live": live, "belt": 24.46, "lead": LEAD, "extra": 0.0, "pair": True, "confirmed": True, "calibrated": True, **more}
        got = s.call("startDynamic", ask)
        if not got["ok"] and got["failures"][0]["code"] == "config-confirm":
            got = s.call("startDynamic", {**ask, "write": got["failures"][0]["token"]})
        self.assertTrue(got["ok"], got)
        time.sleep(1)
        for lane, product, wait in pieces:
            s.world.place(product, True, lane, wait)
        until = time.time() + limit
        while time.time() < until:
            snap = s.read_show()
            if snap["issues"] or sum(snap["arms"]["right"].values()) >= done:
                break
            time.sleep(0.3)
        self.assertEqual(snap["issues"], [], (s.show_run.errors, s.show_run.vision.lines[-6:], snap["t"], snap["items"]))
        time.sleep(1)
        self.ok("endDynamic")
        snap = s.read_show()
        print([(one["lane"], one["product"], one["result"], one["reason"], one.get("next"), one["down"], one["cycle"], one["lateMs"], one["offset"], (one.get("fake") or {}).get("gap")) for one in snap["items"]], snap["values"]["pair"], snap["errors"] if "errors" in snap else "", flush=True)
        self.assertEqual(snap["issues"], [], s.show_run.errors)
        return snap

    def test_pair(self):
        s = self.s
        self.connect()
        s.store.save_progress(loaded(CAMERAS, ARMS))
        base = {"belt": 24.46, "lead": LEAD, "confirmed": True, "calibrated": True, "pair": True}
        self.no("bad-request", "startDynamic", mode="dry", toBox=False, **base)
        self.no("out-of-range", "startDynamic", mode="dry", extra=3, **base)
        # 模擬的手臂搆得比較近，兩個位置只隔 340 mm 左右：第 4 道晚 3 秒放。單件要隔 15 秒才做得來
        snap = self.run_it([("L3", "tape", 0), ("L4", "tape", 3)], False, 2)
        self.assertEqual((snap["arms"]["right"], snap["values"]["pair"]["done"]), ({"done": 2, "missed": 0}, 1))
        self.assertEqual({one["lane"]: one["next"] for one in snap["items"]}, {"L3": "L4", "L4": "L3"})
        # 換產品；左臂照舊
        snap = self.run_it([("L3", "eraser", 0), ("L4", "eraser", 2), ("L2", "tape", 0.2)], True, 2)
        self.assertEqual((snap["arms"]["right"], snap["arms"]["left"]["done"]), ({"done": 2, "missed": 0}, 1))
        for one in snap["items"]:
            self.assertLess(abs(one["fake"]["gap"]), 20, one)
        # 只有第 4 道一件：照樣吸，做完回第 3 道；接著兩組連續來
        snap = self.run_it([("L4", "tape", 0), ("L3", "tape", 36), ("L4", "eraser", 41), ("L3", "eraser", 70), ("L4", "tape", 74)], True, 5, 190)
        self.assertEqual((snap["arms"]["right"], snap["values"]["pair"]["done"]), ({"done": 5, "missed": 0}, 2))
        # 結束後不回原點，換回單件也走得到
        self.assertEqual(s.links["right"].home, "yes")
        snap = self.run_it([("L3", "tape", 0)], False, 1, pair=False)
        self.assertEqual((snap["arms"]["right"]["done"], snap["values"]["pair"]), (1, None))

    def wait_for(self, want, limit=100):
        until = time.time() + limit
        while time.time() < until:
            snap = self.s.read_show()
            if snap["issues"] or want(snap):
                return snap
            time.sleep(0.2)
        self.fail(("等不到", snap["run"], snap["arms"], snap["items"][-3:]))

    def test_switch(self):
        """運轉中換：單件空跑 → 雙道實吸（不必先空跑）→ 只看 → 要確認人員才動 → 單件實吸。鏡頭不停，左臂沒換就不受影響。"""
        s, switched = self.s, lambda snap: not snap["run"]["switching"]
        self.connect()
        s.store.save_progress(loaded(CAMERAS, ARMS))
        self.no("not-ready", "switchRun", mode="show", live=True)
        ask = {"mode": "dry", "live": False, "belt": 24.46, "lead": LEAD, "confirmed": True, "calibrated": True}
        got = s.call("startDynamic", ask)
        if not got["ok"]:
            got = s.call("startDynamic", {**ask, "write": got["failures"][0]["token"]})
        self.assertTrue(got["ok"], got)
        time.sleep(1)
        left, eyes = s.run.workers["left"], s.run.vision
        s.world.place("tape", True, "L3", 0)
        self.wait_for(lambda snap: any(one["steps"] and one["steps"][-1]["name"] == dynamic.CARRY for one in snap["items"]))
        self.ok("switchRun", mode="dry", pair=True)  # 手上有一件：先做完
        self.assertTrue(s.read_show()["run"]["switching"])
        self.no("busy", "switchRun", mode="check")
        snap = self.wait_for(switched)
        self.assertEqual((snap["arms"]["right"]["done"], snap["values"]["pair"]), (1, {"extra": 0.5, "done": 0}))
        self.assertIs(s.run.workers["left"], left)
        self.ok("switchRun", mode="show", live=True, pair=True, extra=0.0)
        snap = self.wait_for(switched)
        self.assertTrue(snap["run"]["live"])
        s.world.place("tape", True, "L3", 0)
        s.world.place("tape", True, "L4", 3)
        snap = self.wait_for(lambda snap: sum(snap["arms"]["right"].values()) >= 3)
        self.assertEqual((snap["arms"]["right"], snap["values"]["pair"]["done"]), ({"done": 3, "missed": 0}, 1))
        self.assertEqual(sum(snap["boxes"].values()), 2)
        self.ok("switchRun", mode="check")
        snap = self.wait_for(switched)
        self.assertEqual((snap["run"]["mode"], snap["active"], snap["running"]["arm"], s.run.vision is eyes and snap["running"]["vision"]), ("check", [], False, True))
        s.world.place("tape", True, "L3", 0)
        self.wait_for(lambda snap: snap["items"][-1]["verdict"] == "defect" and snap["items"][-1]["id"] == 4)
        self.no("not-confirmed", "switchRun", mode="show", live=True)
        self.ok("switchRun", mode="show", live=True, confirmed=True)
        snap = self.wait_for(switched)
        self.assertEqual((snap["values"]["pair"], snap["active"]), (None, ["right", "left"]))
        s.world.place("eraser", True, "L3", 0)
        s.world.place("tape", True, "L2", 1)
        snap = self.wait_for(lambda snap: snap["arms"]["right"]["done"] >= 4 and snap["arms"]["left"]["done"] >= 1)
        self.assertEqual((snap["arms"], snap["items"][3]["arm"]), ({"right": {"done": 4, "missed": 0}, "left": {"done": 1, "missed": 0}}, None))
        self.ok("endDynamic")
        snap = s.read_show()
        self.assertEqual((snap["issues"], s.links["right"].home, s.links["left"].home), ([], "yes", "yes"))

    def test_points(self):
        """兩個位置和舊版現場點動過的一樣；伸不到就說。"""
        s = self.s
        s.store.save_progress(loaded(CAMERAS, ARMS))
        config = s.store.draft(24.46, LEAD)
        spots = dynamic.pair_points(config)
        row, old = config["arms"]["right"], {"L3": (201.76, 189.10, 721.8734), "L4": (139.53, -236.41, 1150.4601)}
        for lane, (x, y, world) in old.items():
            shift = world - spots[lane][0]
            self.assertLess(abs(spots[lane][1] + row["world_x_slope"][0] * shift - x), 20)  # 模擬的底座和真的差十幾 mm
            self.assertLess(abs(spots[lane][2] + row["world_x_slope"][1] * shift - y), 20)
        row["lanes"]["L4"]["x"] += 200
        with self.assertRaises(geo.Refused) as no:
            dynamic.pair_points(config)
        self.assertEqual(no.exception.code, "pair-reach")


if __name__ == "__main__":
    unittest.main()
