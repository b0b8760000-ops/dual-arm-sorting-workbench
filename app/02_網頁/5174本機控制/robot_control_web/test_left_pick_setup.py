import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from robot_control_web.dynamic_pick_runner import DynamicPickRunner
from robot_control_web.left_pick_setup import preview_left_pick

MODEL = {
    "a11": 0.02, "a12": -1.0, "tx": 430,
    "a21": 1.0, "a22": 0.01, "ty": -1020,
}
LEFT = {
    "enabled": False, "port": None, "pick_x_mm": None,
    "lanes": {"L2": {}, "L1": {}}, "ng_boxes": {},
    "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90,
                             "pick": {"eraser": 14, "correction-tape": 15}},
    "lateral_move_at": "hover",
}
CONFIG = {
    "arms": {"right": {"enabled": True, "port": "COM3", "sentinel": [1, 2]}, "left": LEFT},
    "lanes": [
        {"id": "L2", "arm": "left", "y_min_mm": 187.5, "y_max_mm": 245},
        {"id": "L1", "arm": "left", "y_min_mm": 245, "y_max_mm": 310},
    ],
}
POSES = [
    {"grid_id": "ERASER", "cartesian": {"x": 180, "y": -20}},
    {"grid_id": "CORRECTION-TAPE", "cartesian": {"x": 190, "y": 30}},
]
DRAFT = {
    "pick_x_mm": 1020, "min_reach_radius_mm": 138, "port": "COM12",
    "travel_speed_mm_s": 5, "descend_speed_mm_s": 2,
    "lanes": {
        "L2": {"y_min_mm": 190, "y_max_mm": 242, "confirmed_xy": {"x": 230, "y": 2}, "belt_z": 92},
        "L1": {"y_min_mm": 248, "y_max_mm": 303, "confirmed_xy": {"x": 178, "y": 3}, "belt_z": 93},
    },
}


class LeftPickSetupTest(TestCase):
    def test_confirmed_apply_updates_left_only_and_rejects_stale_preview(self):
        import hashlib
        from copy import deepcopy
        from robot_control_web.left_pick_setup import apply_left_pick
        config = deepcopy(CONFIG)
        original = json.dumps(config, indent=2)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(original, encoding="utf-8")
            revision = hashlib.sha256(path.read_bytes()).hexdigest()
            draft = {**DRAFT, "heights_above_belt_mm": {
                "hover": 45, "safe": 110, "release": 95, "pick": {"eraser": 13, "correction-tape": 16}}}
            left = preview_left_pick(config, draft, MODEL, POSES)["arms_left"]
            left["enabled"] = True
            result = apply_left_pick(path, revision, left)
            updated = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(result["applied"])
            self.assertEqual(Path(result["backup"]).read_text(encoding="utf-8"), original)
            self.assertEqual(updated["arms"]["right"], config["arms"]["right"])
            self.assertEqual(updated["lanes"], config["lanes"])
            self.assertEqual(updated["arms"]["left"]["heights_above_belt_mm"]["hover"], 45)
            self.assertTrue(updated["arms"]["left"]["enabled"])
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "重新預覽"):
                apply_left_pick(path, revision, left)
            self.assertEqual(path.read_bytes(), before)

    def test_left_operation_defaults_follow_right_without_copying_calibration(self):
        from copy import deepcopy
        from robot_control_web.left_pick_setup import left_pick_setup_defaults
        config = deepcopy(CONFIG)
        config["arms"]["right"].update(travel_speed_mm_min=3000, descend_speed_mm_min=3000,
                                      align_to_item=True, follow_belt=True)
        original = json.dumps(config)
        defaults = left_pick_setup_defaults(config)
        self.assertEqual(defaults["travel_speed_mm_s"], 50)
        self.assertEqual(defaults["descend_speed_mm_s"], 50)
        preview = preview_left_pick(config, {**DRAFT, "travel_speed_mm_s": 50,
                                          "descend_speed_mm_s": 50}, MODEL, POSES)
        self.assertEqual(preview["arms_left"]["travel_speed_mm_min"], 3000)
        self.assertEqual(preview["arms_left"]["world_x_slope"], [0.02, 1.0])
        self.assertEqual(json.dumps(config), original)

    def test_preview_keeps_prediction_distinct_and_uses_left_affine_columns(self):
        original = json.dumps(CONFIG)
        result = preview_left_pick(CONFIG, DRAFT, MODEL, POSES)
        self.assertEqual(result["missing"], [])
        self.assertAlmostEqual(result["lanes"]["L2"]["predicted_xy"]["x"], 234.4)
        self.assertEqual(result["arms_left"]["lanes"]["L2"],
                         {"world_y": 216.0, "x": 230.0, "y": 2.0, "belt_z": 92.0})
        self.assertEqual(result["arms_left"]["world_x_slope"], [0.02, 1.0])
        self.assertEqual(result["arms_left"]["world_y_slope"], [-1.0, 0.01])
        self.assertEqual(result["arms_left"]["ng_boxes"]["eraser"], {"x": 180.0, "y": -20.0})
        self.assertEqual(result["arms_left"]["descend_speed_mm_min"], 120)
        self.assertFalse(result["arms_left"]["enabled"])
        self.assertFalse(result["arms_left"]["stage1_dry_verified"])
        from robot_control_web.motion_timing import arm_points
        timing = arm_points({"arms": {"left": result["arms_left"]}}, "left")
        self.assertEqual((timing["hover_z"], timing["safe_z"]), (132.0, 193.0))
        self.assertEqual(json.dumps(CONFIG), original)

    def test_preview_exposes_missing_model_and_does_not_substitute_calculated_points(self):
        result = preview_left_pick(CONFIG, {"pick_x_mm": 1020}, None, [])
        self.assertIsNone(result["arms_left"])
        self.assertIn("左手臂示教模型", result["missing"])
        self.assertIn("L1 皮帶面高度", result["missing"])

    def test_preview_rejects_wrong_controller_and_ranges_crossing_lanes(self):
        with self.assertRaisesRegex(ValueError, "右手臂"):
            preview_left_pick(CONFIG, {**DRAFT, "port": "com3"}, MODEL, POSES)
        wide = {**DRAFT, "lanes": {**DRAFT["lanes"],
                                 "L2": {**DRAFT["lanes"]["L2"], "y_max_mm": 259}}}
        with self.assertRaisesRegex(ValueError, "L2"):
            preview_left_pick(CONFIG, wide, MODEL, POSES)

    def test_dual_launch_is_opt_in_and_incomplete_enabled_left_is_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("vision_trigger.py", "arm_picker.py"):
                (folder / name).touch()
            runner = DynamicPickRunner(folder)
            path = folder / "config.json"
            left = preview_left_pick(CONFIG, DRAFT, MODEL, POSES)["arms_left"]
            path.write_text(json.dumps({**CONFIG, "arms": {**CONFIG["arms"], "left": left}}))
            self.assertEqual(runner.prepare_run("dry")[0], ("right",))
            left["enabled"] = True
            path.write_text(json.dumps({**CONFIG, "arms": {**CONFIG["arms"], "left": left}}))
            with patch.object(runner.arm, "start") as start_arm, patch.object(runner.vision, "start"):
                runner.start("dry", upload=False)
                self.assertEqual(start_arm.call_args.args[1], [
                    "--mode", "dry", "--arm", "both", "--yes", "--home", "--skip-box", "--no-upload",
                ])
            left["lanes"]["L1"].pop("belt_z")
            path.write_text(json.dumps({**CONFIG, "arms": {**CONFIG["arms"], "left": left}}))
            with patch.object(runner.vision, "start") as start_vision:
                with self.assertRaisesRegex(ValueError, "L1"):
                    runner.start("dry", upload=False)
                start_vision.assert_not_called()

    def test_left_only_starts_left_and_keeps_that_runs_lane_assignments(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("vision_trigger.py", "arm_picker.py"):
                (folder / name).touch()
            path = folder / "config.json"
            left = preview_left_pick(CONFIG, DRAFT, MODEL, POSES)["arms_left"]
            left["enabled"] = True
            right = {**CONFIG["arms"]["right"], "enabled": False}
            config = {**CONFIG, "arms": {"right": right, "left": left}}
            path.write_text(json.dumps(config), encoding="utf-8")
            runner = DynamicPickRunner(folder)
            with patch.object(runner.arm, "start") as arm, patch.object(runner.vision, "start") as vision:
                runner.start("dry", upload=False)
                self.assertEqual(arm.call_args.args[1][:4], ["--mode", "dry", "--arm", "left"])
                self.assertEqual(runner.status()["run_arms"], ["left"])
                self.assertEqual(runner.show()["run_lane_arms"], {"L2": "left", "L1": "left"})

                # A settings change is for the next start. It must not relabel the last run.
                left["enabled"] = False
                path.write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(runner.show()["run_lane_arms"], {"L2": "left", "L1": "left"})
                vision.reset_mock()
                arm.reset_mock()
                with self.assertRaisesRegex(ValueError, "沒有啟用"):
                    runner.start("live", upload=False)
                vision.assert_not_called()
                arm.assert_not_called()

                runner.start("check", upload=False)
                self.assertEqual(runner.show()["run_lane_arms"], {})
                self.assertEqual(runner.status()["run_arms"], [])
                arm.assert_not_called()


    def test_web_routes_preview_without_file_changes_and_reserve_both_arms_for_dry_run(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from robot_control_web.app import create_app
        from robot_control_web.hardware import HardwareManager
        from robot_control_web.test_initialization_api import FakeCameraCatalog, FakeStore
        from robot_control_web.test_multi_arm_api import Arm

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "02_web" / "5174"
            arm_data = project / "arms" / "left"
            arm_data.mkdir(parents=True)
            (arm_data / "world_to_robot_affine.json").write_text(json.dumps(MODEL), encoding="utf-8")
            (arm_data / "box_poses.json").write_text(json.dumps({"poses": POSES}), encoding="utf-8")
            folder = root / "08_動態吸取"
            folder.mkdir()
            configured = preview_left_pick(CONFIG, DRAFT, MODEL, POSES)["arms_left"]
            configured["enabled"] = True
            path = folder / "config.json"
            path.write_text(json.dumps({**CONFIG, "arms": {**CONFIG["arms"], "left": configured}}),
                            encoding="utf-8")
            saved = path.read_bytes()
            serial = {"COM3": Arm(), "COM12": Arm()}
            hardware = HardwareManager(lambda _: None, lambda: [], arm_factory=serial.__getitem__)
            app = create_app(store=FakeStore(root / "store"), hardware=hardware,
                             camera_catalog=FakeCameraCatalog(), project_root=project,
                             device_key_store=SimpleNamespace(status=lambda: {"saved": False}))
            with TestClient(app) as client:
                blocked = client.post("/api/arms/left/connect", json={"port": "COM3", "confirmed": True})
                self.assertEqual(blocked.status_code, 422, blocked.text)
                for arm_id, port in (("right", "COM3"), ("left", "COM12")):
                    response = client.post(f"/api/arms/{arm_id}/initialize",
                                           json={"port": port, "confirmed": True, "workspace_clear": True})
                    self.assertEqual(response.status_code, 200, response.text)

                response = client.get("/api/arms/left/pick-setup")
                self.assertIn("L1", response.json()["assignments"])
                source_revision = response.json()["source_revision"]
                rejected = client.post("/api/arms/left/pick-setup/preview", json=DRAFT)
                self.assertEqual(rejected.status_code, 409)
                response = client.post("/api/arms/left/pick-setup/preview", json={**DRAFT, "source_revision": source_revision})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertFalse(response.json()["arms_left"]["enabled"])
                self.assertEqual(path.read_bytes(), saved)
                with patch.object(DynamicPickRunner, "start", autospec=True) as launch:
                    response = client.post("/api/dynamic-run/start", json={"mode": "dry", "confirmed": True})
                self.assertEqual(response.status_code, 201, response.text)
                self.assertEqual(launch.call_args.kwargs["plan"][0], ("right", "left"))
                for arm_id, port in (("right", "COM3"), ("left", "COM12")):
                    self.assertEqual(serial[port].close_calls, 1)
                    self.assertFalse(client.get(f"/api/arms/{arm_id}/status").json()["initialization"]["initialized"])
                self.assertEqual(path.read_bytes(), saved)


    def test_alignment_results_keep_arm_and_offset(self):
        from robot_control_web.dynamic_pick_runner import presentation

        rows = [
            {"t": 1, "text": "[right] L3 eraser → picked 對準偏移=+1.0mm ID=7"},
            {"t": 2, "text": "[left] L1 eraser → picked 對準偏移=-1.8mm（已到手臂可及或滑道邊界） ID=8"},
        ]
        events = presentation([], rows)["events"]
        self.assertEqual([(e["arm_id"], e["align_offset_mm"], e["align_limited"]) for e in events],
                         [("left", -1.8, True), ("right", 1.0, False)])

