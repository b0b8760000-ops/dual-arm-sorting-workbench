"""Read-only workstation overview, using the same saved-file layouts as 5174."""

import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.hardware import HardwareManager
from robot_control_web.motion_timing import dynamic_config_path
from robot_control_web.test_initialization_api import FakeCameraCatalog, FakeStore


MODEL = {"a11": 1.1, "a12": 0.2, "tx": 30.0, "a21": 0.3, "a22": -1.0, "ty": 40.0,
         "ok": True, "point_count": 5, "mean_error_mm": 0.27, "max_error_mm": 0.63,
         "source": "DO-NOT-EXPOSE-model", "api_key": "DO-NOT-EXPOSE-model-key"}
POSE = {"grid_id": "NG3", "cartesian": {"x": 121.0, "y": -141.0, "z": 88.0,
        "a": 0.0, "b": 0.0, "c": 0.0, "extra": "DO-NOT-EXPOSE-pose"},
        "joints": {f"J{i}": float(i) for i in range(1, 7)},
        "recorded_at_utc": "2026-12-01T12:00:00+00:00", "api_key": "DO-NOT-EXPOSE-box"}


class WorkstationApiTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "arm-project" / "web" / "5174"
        self.root.mkdir(parents=True)
        self.dynamic_path = dynamic_config_path(self.root)
        self.calibration_path = self.root / "overhead_measurement_calibrations.json"
        self.dynamic = {
            "belt": {"speed_mm_s": 12.65},
            "timing": {"lead_time_s": 2, "lateral_move_s": 4, "api_key": "DO-NOT-EXPOSE-timing"},
            "camera": {"device_id": "camera-top", "index": 3, "width": 1280, "height": 720,
                       "api_key": "DO-NOT-EXPOSE-camera"},
            "lanes": [{"id": "L3", "arm": "right", "y_min_mm": 70, "y_max_mm": 138.5,
                       "private": "DO-NOT-EXPOSE-lane"}],
            "arms": {
                "right": {"enabled": True, "port": "COM11", "pick_x_mm": 345,
                          "lanes": {"L3": {"x": 205.1, "y": 18.2, "belt_z": 46.3, "world_y": 104.25,
                                           "api_key": "DO-NOT-EXPOSE-lane-point"}},
                          "ng_boxes": {"eraser": {"x": -21.22, "y": -188.61},
                                       "correction-tape": {"x": -22.76, "y": 177.98}},
                          "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90,
                                                    "pick": {"eraser": 14, "correction-tape": 15},
                                                    "api_key": "DO-NOT-EXPOSE-height"},
                          "stage1_dry_verified": True, "align_to_item": False,
                          "follow_belt": True, "continuous_path": False},
                "left": {"enabled": False, "port": None, "pick_x_mm": None, "lanes": {}, "ng_boxes": {}}
            },
            "render": {"api_url": "DO-NOT-EXPOSE-url", "api_key": "DO-NOT-EXPOSE-render"},
            "api_key": "DO-NOT-EXPOSE-root",
        }
        self.calibrations = {"version": 1, "devices": {
            device: {"device_id": device, "frame_size": [1280, 720], "fit_max_error_mm": error,
                     "points": [{"pixel": [0, 0], "world_mm": [0, 0]}] * 4,
                     "homography": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                     "validations": [{"marker_id": "CHECK", "error_mm": 0.24,
                                      "source_file": "DO-NOT-EXPOSE-validation"}],
                     "api_key": "DO-NOT-EXPOSE-calibration"}
            for device, error in (("camera-left", 0.11), ("camera-middle", 0.22), ("camera-top", 0.33))
        }}
        self.write(self.dynamic_path, self.dynamic)
        self.write(self.calibration_path, self.calibrations)
        self.model_path = self.root / "right_arm_web_world_to_robot_affine.json"
        self.box_path = self.root / "right_arm_web_box_poses.json"
        self.write(self.model_path, MODEL)
        self.write(self.box_path, {"poses": [POSE]})
        self.hardware_calls = []

        def forbidden_hardware(*args):
            self.hardware_calls.append(args)
            raise AssertionError("The workstation snapshot must not connect hardware")

        hardware = HardwareManager(forbidden_hardware, forbidden_hardware, arm_factory=forbidden_hardware)
        app = create_app(store=FakeStore(self.base / "store"), hardware=hardware,
                         camera_catalog=FakeCameraCatalog(), project_root=self.root,
                         device_key_store=SimpleNamespace(status=lambda: {"saved": False}))
        self.client = TestClient(app)

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def get_snapshot(self):
        response = self.client.get("/api/workstation")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_saved_settings_come_from_the_dynamic_file_and_profile_sources(self):
        data = self.get_snapshot()
        self.assertTrue(data["read_only"])
        self.assertIsNotNone(datetime.fromisoformat(data["read_at_utc"]).utcoffset())
        self.assertEqual(data["sources"], {"dynamic_config": str(self.dynamic_path),
                                          "calibrations": str(self.calibration_path)})
        self.assertEqual(data["timing"], {"belt_speed_mm_s": 12.65, "lead_time_s": 2, "lateral_move_s": 4})
        self.assertEqual(data["camera"], {"device_id": "camera-top", "index": 3, "width": 1280, "height": 720})
        self.assertEqual(data["lanes"], [{"id": "L3", "arm": "right", "y_min_mm": 70, "y_max_mm": 138.5}])
        right = data["arms"]["right"]
        self.assertEqual(right["port"], "COM11")
        self.assertEqual(right["pick_x_mm"], 345)
        self.assertEqual(right["ng_boxes"], self.dynamic["arms"]["right"]["ng_boxes"])
        self.assertEqual(right["lanes"]["L3"], {"x": 205.1, "y": 18.2, "belt_z": 46.3, "world_y": 104.25})
        self.assertEqual(right["teaching_model"]["a11"], 1.1)
        self.assertEqual(right["teaching_model"]["point_count"], 5)
        self.assertEqual(right["source_files"], {"teaching_model": str(self.model_path), "manual_boxes": str(self.box_path)})
        self.assertEqual(right["manual_box_poses"][0]["cartesian"]["x"], 121.0)
        self.assertEqual(right["manual_box_poses"][0]["grid_id"], "NG3")
        self.assertEqual(right["stage1_dry_verified"], True)
        self.assertEqual(data["capabilities"], {"three_camera_correction": False, "visual_pickup_verification": False,
                      "dynamic_pick_point_selection": False, "left_transform_inference": False})

    def test_geometric_camera_records_are_keyed_by_stable_device_id(self):
        data = self.get_snapshot()
        cameras = {row["device_id"]: row for row in data["cameras"]}
        self.assertEqual(set(cameras), {"camera-left", "camera-middle", "camera-top"})
        self.assertEqual(cameras["camera-top"]["frame_size"], [1280, 720])
        self.assertEqual(cameras["camera-top"]["fit_max_error_mm"], 0.33)
        self.assertEqual(cameras["camera-top"]["point_count"], 4)
        self.assertEqual(cameras["camera-top"]["validations"], [{"error_mm": 0.24}])

    def test_missing_left_calibration_is_unknown_and_never_copied_from_right(self):
        left = self.get_snapshot()["arms"]["left"]
        self.assertFalse(left["enabled"])
        self.assertIsNone(left["port"])
        self.assertIsNone(left["pick_x_mm"])
        self.assertIsNone(left["teaching_model"])
        self.assertEqual(left["manual_box_poses"], [])
        self.assertEqual(left["lanes"], {})

    def test_left_saved_data_is_independent_when_present(self):
        left_model = {**MODEL, "tx": 188.0, "ok": False}
        self.write(self.root / "arms" / "left" / "world_to_robot_affine.json", left_model)
        self.write(self.root / "arms" / "left" / "box_poses.json", {"poses": [{**POSE, "grid_id": "LEFT"}]})
        self.dynamic["arms"]["left"].update(enabled=True, port="COM12", pick_x_mm=310)
        self.write(self.dynamic_path, self.dynamic)
        data = self.get_snapshot()
        self.assertEqual(data["arms"]["left"]["teaching_model"]["tx"], 188.0)
        self.assertFalse(data["arms"]["left"]["teaching_model"]["ok"])
        self.assertEqual(data["arms"]["left"]["manual_box_poses"][0]["grid_id"], "LEFT")
        self.assertEqual(data["arms"]["right"]["teaching_model"]["tx"], 30.0)

    def test_right_source_file_follows_the_existing_migration_marker(self):
        migrated = self.root / "arms" / "right"
        self.write(migrated / "world_to_robot_affine.json", {**MODEL, "tx": 99.0})
        self.write(migrated / "box_poses.json", {"poses": [{**POSE, "grid_id": "MIGRATED"}]})
        # Unapproved copied files alone cannot change the active data source.
        self.assertEqual(self.get_snapshot()["arms"]["right"]["teaching_model"]["tx"], 30.0)
        (migrated / "MIGRATED_FROM.txt").write_text("fixture", encoding="utf-8")
        right = self.get_snapshot()["arms"]["right"]
        self.assertEqual(right["teaching_model"]["tx"], 99.0)
        self.assertEqual(right["manual_box_poses"][0]["grid_id"], "MIGRATED")
        self.assertEqual(right["source_files"]["teaching_model"], str(migrated / "world_to_robot_affine.json"))

    def test_invalid_or_missing_sources_do_not_hide_other_saved_values(self):
        self.calibration_path.write_text("{invalid-json", encoding="utf-8")
        self.model_path.write_text("[]", encoding="utf-8")
        data = self.get_snapshot()
        self.assertEqual(data["cameras"], [])
        self.assertIsNone(data["arms"]["right"]["teaching_model"])
        self.assertEqual(data["arms"]["right"]["ng_boxes"]["eraser"], {"x": -21.22, "y": -188.61})
        self.assertEqual(data["arms"]["right"]["manual_box_poses"][0]["grid_id"], "NG3")
        self.assertEqual(data["timing"]["belt_speed_mm_s"], 12.65)
        errors = {error["source"] for error in data["errors"]}
        self.assertIn(str(self.calibration_path), errors)
        self.assertIn(str(self.model_path), errors)

    def test_missing_dynamic_file_keeps_teaching_and_camera_geometry(self):
        self.dynamic_path.rename(self.dynamic_path.with_suffix(".unavailable"))
        data = self.get_snapshot()
        self.assertIsNone(data["timing"]["belt_speed_mm_s"])
        self.assertIsNone(data["arms"]["right"]["enabled"])
        self.assertEqual(data["arms"]["right"]["ng_boxes"], {})
        self.assertTrue(data["arms"]["right"]["teaching_model"]["ok"])
        self.assertEqual(len(data["cameras"]), 3)
        self.assertIn(str(self.dynamic_path), {error["source"] for error in data["errors"]})

    def test_wrong_scalar_types_are_unknown_instead_of_coerced(self):
        self.dynamic["belt"]["speed_mm_s"] = True
        self.dynamic["timing"]["lead_time_s"] = "2"
        self.dynamic["camera"]["index"] = False
        self.dynamic["arms"]["right"]["enabled"] = "false"
        self.dynamic["arms"]["right"]["ng_boxes"]["eraser"]["x"] = float("nan")
        self.dynamic["arms"]["right"]["follow_belt"] = 1
        self.write(self.dynamic_path, self.dynamic)
        data = self.get_snapshot()
        self.assertIsNone(data["timing"]["belt_speed_mm_s"])
        self.assertIsNone(data["timing"]["lead_time_s"])
        self.assertIsNone(data["camera"]["index"])
        self.assertIsNone(data["arms"]["right"]["enabled"])
        self.assertIsNone(data["arms"]["right"]["follow_belt"])
        self.assertIsNone(data["arms"]["right"]["ng_boxes"]["eraser"]["x"])
        self.assertEqual(data["timing"]["lateral_move_s"], 4)
        self.assertTrue(data["errors"])

    def test_snapshot_returns_only_whitelisted_fields(self):
        encoded = json.dumps(self.get_snapshot())
        self.assertNotIn("DO-NOT-EXPOSE", encoded)
        self.assertNotIn("api_key", encoded)
        self.assertNotIn("homography", encoded)
        self.assertNotIn("render", encoded)

    def test_request_never_changes_source_contents_mtimes_or_connects_hardware(self):
        def file_state():
            return {str(path): (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in self.base.rglob("*") if path.is_file()}
        before = file_state()
        self.get_snapshot()
        self.get_snapshot()
        self.assertEqual(before, file_state())
        self.assertEqual(self.hardware_calls, [])


if __name__ == "__main__":
    unittest.main()
