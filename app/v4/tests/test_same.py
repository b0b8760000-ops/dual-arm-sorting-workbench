"""前端與後端各有一份幾何、範圍與判定；拿同樣的輸入比，兩邊要一樣。"""
import json
import math
import os
import random
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import geo  # noqa: E402

SRC = os.path.abspath(os.path.join(HERE, "..", "..", "web", "src")).replace("\\", "/")
JS = """
import { readFileSync } from "node:fs";
const at = (name) => import("file:///%s/" + name);
const { project } = await at("scene/lens.js"), { tipOf, moveTip } = await at("arm/kinematics.js"), rules = await at("arm/rules.js"), measure = await at("flow/measure.js"), targets = await at("flow/targets.js");
const { cases } = JSON.parse(readFileSync(0, "utf8"));
const out = {
  project: cases.project.map(([id, p]) => project(id, p)), tip: cases.poses.map((p) => tipOf(p)), move: cases.moves.map(([p, x, y, z]) => moveTip(p, { x, y, z })),
  robot: cases.robot.map(([arm, x, y]) => rules.worldToRobot(arm, { x, y, z: 0 })), limits: rules.LIMITS, zones: rules.ZONES, speed: rules.SPEED, step: rules.STEP, min: rules.MIN_REACH, std: measure.STANDARD, crosses: targets.CAMERA_CROSSES,
  camera: cases.camera.map(([id, p, c]) => measure.judgeCamera(id, p, c)), arm: cases.arm.map((p) => measure.judgeArm(p)),
};
console.log(JSON.stringify(out));
""" % SRC


class Same(unittest.TestCase):
    def test_same(self):
        rng = random.Random(3)
        near = lambda a, b, tol=1e-3: self.assertTrue(all(abs(x - y) <= tol for x, y in zip(a, b)), (a, b))
        camera, arm = [], []
        for name in geo.CAMERAS:
            for spoil in (0, 0, 14):
                rows = [{"id": k, "pixel": [v + rng.gauss(0, 0.3) for v in geo.project(name, *w)], "world": list(w)} for k, w in geo.CROSSES[name].items()]
                rows[3]["pixel"][0] += spoil
                camera.append((name, [r for r in rows if r["id"] not in "AB"], [r for r in rows if r["id"] in "AB"]))
        for side in geo.ARMS:
            for spoil in (0, 6):
                spots = [(850, 130), (780, 125), (960, 75), (1010, 130), (860, 65)]
                rows = [{"id": str(i), "world": list(w), "arm": [v + rng.gauss(0, 0.3) for v in geo.apply_affine(geo.drawn_affine(side), w)]} for i, w in enumerate(spots)]
                rows[2]["arm"][1] += spoil
                arm.append(rows)
        poses = [[rng.uniform(-90, 90), rng.uniform(-20, 40), rng.uniform(-20, 40), rng.uniform(-40, 40), rng.uniform(-100, 0), rng.uniform(-90, 90)] for _ in range(20)]
        moves = []
        for pose in poses:
            at = geo.tip_of(pose)
            moves.append([pose, at["x"] + rng.uniform(-15, 15), at["y"] + rng.uniform(-15, 15), at["z"] + rng.uniform(-15, 15)])
        for _ in range(10):
            moves.append([geo.solve_down(200, rng.uniform(-60, 60), 100), rng.uniform(150, 230), rng.uniform(-90, 90), rng.uniform(20, 120)])
        cases = {"project": [(c, [*w, 0]) for c in geo.CAMERAS for w in geo.CROSSES[c].values()], "poses": poses, "moves": moves, "robot": [(a, rng.uniform(700, 1100), rng.uniform(50, 350)) for a in geo.ARMS for _ in range(5)], "camera": camera, "arm": arm}
        done = subprocess.run(["node", "--input-type=module", "-e", JS], input=json.dumps({"cases": cases}), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        js = json.loads(done.stdout)
        for (name, p), got in zip(cases["project"], js["project"]):
            near(geo.project(name, *p), got, 1e-6)
        for pose, got in zip(poses, js["tip"]):
            near(geo.tip_of(pose).values(), [got[a] for a in "xyz"], 0.01)
        for row, got in zip(moves, js["move"]):
            mine = geo.move_tip(*row)
            self.assertEqual(mine is None, got is None, row)
            if mine:
                near([v for v in geo.tip_of(mine).values()], row[1:], 0.05)
                near(mine[:5], got[:5], 0.05)
        for (side, x, y), got in zip(cases["robot"], js["robot"]):
            near(geo.apply_affine(geo.drawn_affine(side), (x, y)), (got["x"], got["y"]), 1e-3)  # 前端四捨五入到小數 3 位
        for (name, p, c), got in zip(camera, js["camera"]):
            mine = geo.judge_camera(name, p, c)
            self.assertEqual((mine["pass"], (mine["blame"] or {}).get("id")), (got["pass"], (got["blame"] or {}).get("id")))
            near([one["error"] for one in mine["checks"]], [one["error"] for one in got["checks"]], 1e-3)
        for p, got in zip(arm, js["arm"]):
            mine = geo.judge_arm(p)
            self.assertEqual((mine["pass"], (mine["blame"] or {}).get("id")), (got["pass"], (got["blame"] or {}).get("id")))
            near([one["error"] for one in mine["points"]], [one["error"] for one in got["points"]], 1e-3)
        print("\n前端的範圍", json.dumps([js["limits"], js["zones"], js["speed"], js["step"], js["min"], js["std"]], ensure_ascii=False))
        for side in geo.ARMS:
            for axis in "xyz":
                near(geo.LIMITS[side][axis], js["limits"][side][axis])
        for zone in ("belt", "bin"):
            for axis in "xyz":
                near(geo.SIM_ZONES[zone][axis], js["zones"][zone][axis])
        self.assertEqual((js["speed"]["min"], js["speed"]["max"], js["step"]["min"], js["step"]["max"], js["min"]), (*geo.SPEED, *geo.STEP, geo.MIN_REACH))
        for name in geo.CAMERAS:
            theirs = {one["id"]: (one["x"], one["y"]) for one in [*js["crosses"][name]["fit"], *js["crosses"][name]["check"]]}
            self.assertEqual(theirs, {k: tuple(v) for k, v in geo.CROSSES[name].items()})


if __name__ == "__main__":
    unittest.main(verbosity=2)
