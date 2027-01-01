import json
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest

from robot_control_web import motion_timing as mt

LIMITS = {"x": (80.0, 280.0), "y": (-190.0, 180.0), "z": (30.0, 260.0)}
BASE = {"lane_a": {"x": 200, "y": 20}, "lane_b": {"x": 200, "y": 80}, "box": {"x": 150, "y": -120},
        "hover_z": 90, "pick_z": 55, "safe_z": 130, "release_z": 100, "dwell_s": 0.3, "use_pump": True}


class FakeArm:
    def __init__(self, clock):
        self.clock, self.commands = clock, []

    def send_msg(self, text, wait_ok, wait_idle):
        assert wait_ok and wait_idle
        self.commands.append(text)
        self.clock.now += 1.0

    def pump_suction(self):
        self.commands.append("pump_on")

    def pump_off(self):
        self.commands.append("pump_off")
        self.clock.now += 1.0


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def run(kind, points, repeats=2, current=None, root=None):
    clock = Clock()
    arm = FakeArm(clock)
    store = mt.TimingStore(Path(root))
    runner = mt.TimingRunner(store, clock=clock, sleep=lambda s: setattr(clock, "now", clock.now + s))

    @contextmanager
    def session():
        yield arm

    runner.start(kind=kind, points=mt.validate_points(kind, points, LIMITS), repeats=repeats, speed=25,
                 open_session=session, command_text=lambda x, y, z, s: f"X{x:g} Y{y:g} Z{z:g} F{int(s * 60)}",
                 read_pose=lambda _arm: current or {"x": 200, "y": 0, "z": 140}, background=False)
    return runner.status(), arm, store


class ValidateTests(unittest.TestCase):
    def test_rejects_pick_above_hover(self):
        with self.assertRaisesRegex(ValueError, "吸取高度"):
            mt.validate_points("descend", {**BASE, "pick_z": 95}, LIMITS)

    def test_rejects_out_of_limits(self):
        with self.assertRaisesRegex(ValueError, "超出"):
            mt.validate_points("descend", {**BASE, "lane_a": {"x": 300, "y": 0}}, LIMITS)

    def test_rejects_missing_lane_b(self):
        with self.assertRaisesRegex(ValueError, "等待點 B"):
            mt.validate_points("lane_change", {**BASE, "lane_b": None}, LIMITS)

    def test_rejects_hover_above_safe(self):
        with self.assertRaisesRegex(ValueError, "安全高度"):
            mt.validate_points("descend", {**BASE, "hover_z": 140}, LIMITS)


class BeltPassTests(unittest.TestCase):
    def test_split_track_piece_is_refused(self):
        # Real case 2026-12-01: one eraser split into #3 (15 frames, 0.64 s, 12.5 mm/s) and #4 (183 frames, 8.63 s).
        self.assertIn("太短", mt.belt_pass_problem({"status": "ready", "duration_s": 0.64, "frame_count": 15}))
        self.assertEqual(mt.belt_pass_problem({"status": "ready", "duration_s": 8.63, "frame_count": 183}), "")

    def test_needs_both_time_and_frames(self):
        self.assertTrue(mt.belt_pass_problem({"status": "ready", "duration_s": 5.0, "frame_count": 10}))
        # Real case: slow recognition (~3.5 fps) still gives a whole 8 s pass.
        self.assertEqual(mt.belt_pass_problem({"status": "ready", "duration_s": 8.08, "frame_count": 31}), "")
        self.assertTrue(mt.belt_pass_problem({"status": "ready", "duration_s": 2.5, "frame_count": 90}))
        self.assertTrue(mt.belt_pass_problem({"status": "unusable", "duration_s": 9.0, "frame_count": 200}))


class ArmSpeedTests(unittest.TestCase):
    CONFIG = """{
  "timing": {"lead_time_s": 1.07, "lateral_move_s": 3},
  "arms": {
    "right": {"travel_speed_mm_min": 1500, "descend_speed_mm_min": 1500,
              "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90, "pick": {"eraser": 14, "correction-tape": 15}}},
    "left": {"travel_speed_mm_min": 1500, "descend_speed_mm_min": 1500}
  }
}"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.path.write_text(self.CONFIG, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_speeds_change_only_right_arm_and_never_touch_lead(self):
        result = mt.set_arm_speeds(self.path, 50, 50)
        config = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(config["arms"]["right"]["travel_speed_mm_min"], 3000)
        self.assertEqual(config["arms"]["right"]["descend_speed_mm_min"], 3000)
        self.assertEqual(config["arms"]["left"]["travel_speed_mm_min"], 1500)
        # 實測下降時間幾乎不隨速度變（25→50 mm/s：1.07→1.12 秒），所以提前量不自動改
        self.assertEqual(config["timing"]["lead_time_s"], 1.07)
        self.assertEqual(result["lead_time_s"], {"old": 1.07, "new": 1.07})

    def test_travel_only_keeps_lead(self):
        mt.set_arm_speeds(self.path, 40, 25)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["timing"]["lead_time_s"], 1.07)

    def test_limits(self):
        with self.assertRaises(ValueError):
            mt.set_arm_speeds(self.path, 80, 25)
        with self.assertRaises(ValueError):
            mt.set_arm_speeds(self.path, 25, 2)


class CameraExposureTests(unittest.TestCase):
    def test_set_fixed_then_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"camera": {"index": 3, "exposure": null}, "vision": {"exposure": 5}}', encoding="utf-8")
            self.assertEqual(mt.set_camera_exposure(path, -7)["exposure"], {"old": None, "new": -7.0})
            config = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((config["camera"]["exposure"], config["vision"]["exposure"]), (-7, 5))
            mt.set_camera_exposure(path, None)
            self.assertIsNone(json.loads(path.read_text(encoding="utf-8"))["camera"]["exposure"])
            with self.assertRaises(ValueError):
                mt.set_camera_exposure(path, 3)


class PlanTests(unittest.TestCase):
    def test_setup_rises_before_moving_when_low(self):
        steps = mt.setup_steps(mt.validate_points("descend", BASE, LIMITS), {"x": 150, "y": 0, "z": 40})
        self.assertEqual(("move", "先往上升到安全高度", 150, 0, 130), steps[0])
        self.assertEqual(90, steps[-1][4])

    def test_setup_keeps_height_when_already_high(self):
        steps = mt.setup_steps(mt.validate_points("descend", BASE, LIMITS), {"x": 150, "y": 0, "z": 200})
        self.assertEqual([200, 130, 90], [step[4] for step in steps])

    def test_hover_lane_change_is_single_move(self):
        points = mt.validate_points("lane_change", {**BASE, "lateral_mode": "hover"}, LIMITS)
        segments = mt.repeat_segments("lane_change", points)
        self.assertEqual([1, 1], [len(steps) for _, steps in segments])


class RunnerTests(unittest.TestCase):
    def test_descend_records_each_repeat_and_saves(self):
        with tempfile.TemporaryDirectory() as root:
            status, arm, store = run("descend", BASE, repeats=3, root=root)
            self.assertEqual("done", status["status"])
            self.assertEqual(3, len(status["run"]["repeats"]))
            self.assertEqual({"下降": 1.0, "上升": 1.0}, status["run"]["repeats"][0]["segments"])
            saved = store.read()
            self.assertEqual(1, len(saved["arm_runs"]))
            self.assertEqual("descend", saved["last_points"]["kind"])
            summary = mt.arm_summary(saved["arm_runs"])
            self.assertEqual(3, summary["descend"]["segments"]["下降"]["count"])

    def test_cycle_uses_pump_and_turns_it_off_at_end(self):
        with tempfile.TemporaryDirectory() as root:
            status, arm, _ = run("cycle", BASE, repeats=1, root=root)
            self.assertEqual("done", status["status"])
            self.assertIn("pump_on", arm.commands)
            self.assertEqual("pump_off", arm.commands[-1])
            # 7 moves + 0.3 s dwell + 1 s pump_off inside the cycle
            self.assertAlmostEqual(8.3, status["run"]["repeats"][0]["segments"]["整圈"], places=3)

    def test_controller_error_is_reported_and_saved(self):
        with tempfile.TemporaryDirectory() as root:
            clock = Clock()
            store = mt.TimingStore(Path(root))
            runner = mt.TimingRunner(store, clock=clock)

            class Broken(FakeArm):
                def send_msg(self, *args, **kwargs):
                    raise RuntimeError("controller alarm")

            @contextmanager
            def session():
                yield Broken(clock)

            runner.start(kind="descend", points=mt.validate_points("descend", BASE, LIMITS), repeats=1, speed=25,
                         open_session=session, command_text=lambda *a: "", read_pose=lambda _a: {"x": 0, "y": 0, "z": 200},
                         background=False)
            self.assertEqual("error", runner.status()["status"])
            self.assertIn("controller alarm", runner.status()["run"]["detail"])
            self.assertEqual("error", store.read()["arm_runs"][0]["status"])


class SuggestionTests(unittest.TestCase):
    def test_suggestions_from_belt_and_arm(self):
        belt = mt.belt_summary([{"speed_mm_s": 23.5}, {"speed_mm_s": 24.5}])
        runs = [{"status": "done", "kind": "lane_change", "speed_mm_s": 25, "repeats": [
                    {"segments": {"換道 A→B": 2.0, "換道 B→A": 2.4}}]},
                {"status": "done", "kind": "cycle", "speed_mm_s": 25, "repeats": [{"segments": {"整圈": 8.0}}]},
                {"status": "error", "kind": "cycle", "repeats": [{"segments": {"整圈": 99.0}}]}]
        result = mt.suggestions(belt, mt.arm_summary(runs))
        self.assertEqual(24.0, result["belt_speed_mm_s"]["value"])
        self.assertEqual(2.4, result["lateral_move_s"]["value"])
        self.assertEqual(8.0, result["cycle_s"]["value"])
        self.assertEqual(192.0, result["min_spacing_mm"]["value"])


class DynamicConfigTests(unittest.TestCase):
    def test_apply_changes_only_numbers_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            original = ('{\n  "belt": {\n    "speed_mm_s": 23.67,\n    "_speed_來源": "x speed_mm_s",\n'
                        '    "speed_tolerance_ratio": 0.15\n  },\n'
                        '  "lanes": [{"id": "L4", "y_min_mm": 0}],\n'
                        '  "timing": {\n    "lead_time_s": 1.2,\n    "lateral_move_s": 1.0\n  }\n}\n')
            path.write_text(original, encoding="utf-8")
            result = mt.apply_to_dynamic_config(path, {"belt_speed_mm_s": 24.1, "lateral_move_s": 2.35})
            text = path.read_text(encoding="utf-8")
            config = json.loads(text)
            self.assertEqual(24.1, config["belt"]["speed_mm_s"])
            self.assertEqual(2.35, config["timing"]["lateral_move_s"])
            self.assertEqual(1.2, config["timing"]["lead_time_s"])
            self.assertIn('"lanes": [{"id": "L4", "y_min_mm": 0}]', text)
            self.assertEqual(original, Path(result["backup"]).read_text(encoding="utf-8"))

    def test_apply_rejects_unknown_field(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            path.write_text('{"belt": {"speed_mm_s": 1}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                mt.apply_to_dynamic_config(path, {"pick_x_mm": 3})


class TimingApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from robot_control_web.app import create_app
        from robot_control_web.test_overhead_api import FakeCameraCatalog, FakeMotion, FakeStore, SampleCamera
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.project = base / "02_網頁" / "5174本機控制"
        self.project.mkdir(parents=True)
        self.config = base / "08_動態吸取" / "config.json"
        self.config.parent.mkdir()
        self.config.write_text('{"belt": {"speed_mm_s": 23.67}, "timing": {"lead_time_s": 1.2, "lateral_move_s": 1.0}}',
                               encoding="utf-8")
        self.client = TestClient(create_app(store=FakeStore(self.directory.name), hardware=SampleCamera(),
                                            motion=FakeMotion(), camera_catalog=FakeCameraCatalog(),
                                            project_root=self.project))

    def tearDown(self):
        self.directory.cleanup()

    def test_overview_stopwatch_trials_and_apply(self):
        overview = self.client.get("/api/timing").json()
        self.assertEqual([], overview["belt_trials"])
        self.assertEqual(23.67, overview["dynamic_config"]["values"]["belt_speed_mm_s"])
        for elapsed in (8.0, 8.5):
            response = self.client.post("/api/timing/belt-trials",
                                        json={"source": "stopwatch", "distance_mm": 200, "elapsed_s": elapsed})
            self.assertEqual(201, response.status_code, response.text)
        overview = self.client.get("/api/timing").json()
        self.assertEqual(2, overview["belt_summary"]["count"])
        value = overview["suggestions"]["belt_speed_mm_s"]["value"]
        locked = self.client.post("/api/timing/apply-to-dynamic", json={"values": {"belt_speed_mm_s": value}})
        self.assertEqual(423, locked.status_code)
        applied = self.client.post("/api/timing/apply-to-dynamic",
                                   json={"confirmed": True, "values": {"belt_speed_mm_s": value}})
        self.assertEqual(200, applied.status_code, applied.text)
        self.assertEqual(value, json.loads(self.config.read_text(encoding="utf-8"))["belt"]["speed_mm_s"])

    def test_arm_run_needs_confirmation_and_valid_points(self):
        self.assertEqual(423, self.client.post("/api/timing/arm-run/start",
                                               json={"kind": "descend", "points": BASE}).status_code)
        bad = self.client.post("/api/timing/arm-run/start",
                               json={"confirmed": True, "kind": "descend", "points": {**BASE, "pick_z": 120}})
        self.assertEqual(422, bad.status_code)
        not_ready = self.client.post("/api/timing/arm-run/start",
                                     json={"confirmed": True, "kind": "descend", "points": BASE, "speed": 25})
        self.assertIn(not_ready.status_code, (409, 423))
        self.assertEqual("idle", self.client.get("/api/timing").json()["runner"]["status"])


if __name__ == "__main__":
    unittest.main()
