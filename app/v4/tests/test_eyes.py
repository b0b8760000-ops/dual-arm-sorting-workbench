"""鏡頭：影像上真的找得到十字、算得出誤差；辨識程式真的跑模擬畫面。"""
import json
import os
import random
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import geo  # noqa: E402
import eyes  # noqa: E402
import simworld  # noqa: E402

PAINTER = simworld.Painter(os.path.join(HERE, "assets"))


class Eyes(unittest.TestCase):
    def solve(self, camera, shift=None):
        rng = random.Random(3)
        spots = {key: ((x + 7, y + 6) if key == shift else (x, y)) for key, (x, y) in geo.CROSSES[camera].items()}
        frame = eyes.upright(PAINTER.frame(camera, crosses=spots.values()), geo.MOUNT[camera])
        rows = []
        for key, world in geo.CROSSES[camera].items():
            at = geo.project(camera, *spots[key])
            found = eyes.find_cross(frame, (at[0] + rng.uniform(-5, 5), at[1] + rng.uniform(-5, 5)))
            self.assertIsNotNone(found, (camera, key))
            rows.append({"id": key, "pixel": found, "world": list(world)})
        return geo.judge_camera(camera, [r for r in rows if r["id"] not in "AB"], [r for r in rows if r["id"] in "AB"])

    def test_calibrate(self):
        for camera in geo.CAMERAS:
            got = self.solve(camera)
            print(camera, [round(one["error"], 2) for one in got["checks"]])
            self.assertTrue(got["pass"], got)

    def test_shifted_paper_is_blamed(self):
        got = self.solve("main", "4")
        self.assertFalse(got["pass"])
        self.assertEqual((got["blame"]["kind"], got["blame"]["id"]), ("point", "4"))

    def test_no_cross(self):
        frame = PAINTER.frame("main", crosses=[(215, 45)])
        self.assertIsNone(eyes.find_cross(frame, geo.project("main", 265, 200)))
        self.assertIsNone(eyes.find_cross(PAINTER.frame("main"), geo.project("main", 215, 51)))  # 皮帶邊線不是十字

    def test_side_camera_finds_item(self):
        detector = eyes.Detector()
        model = eyes.APP / "08_動態吸取" / "best (9).pt"
        try:
            for lane, (arm, y0, y1) in geo.LANES.items():
                points = [{"pixel": geo.project(arm, *w), "world": w} for w in geo.CROSSES[arm].values()]
                matrix = geo.matrix_of(geo.fit_homography(points))
                for product in geo.PRODUCTS:
                    x, y = geo.BASE[arm]["pickX"] + 8, (y0 + y1) / 2 + 3
                    frame = eyes.upright(PAINTER.frame(arm, still={"product": product, "bad": False, "x": x, "y": y, "at": "belt"}), geo.MOUNT[arm])
                    got = eyes.find_item(detector, model, frame, matrix, (geo.BASE[arm]["pickX"], (y0 + y1) / 2), geo.CLASS_OF[product], (y0, y1))
                    self.assertIsNotNone(got, (lane, product))
                    print(lane, product, round(got[0] - x, 1), round(got[1] - y, 1))
                    self.assertLess(abs(got[0] - x) + abs(got[1] - y), 5)
            self.assertFalse(detector.ask(os.path.join(HERE, "geo.py"))["ok"])  # 壞模型
            self.assertTrue(detector.ask(model)["ok"])
        finally:
            detector.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
