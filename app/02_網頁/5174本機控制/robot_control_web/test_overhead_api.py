import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.camera_profile import camera_device_id, camera_marker_filename
from robot_control_web.test_initialization_api import FakeArm, FakeCameraCatalog, FakeHardware, FakeMotion, FakeStore


class SampleCamera(FakeHardware):
    def __init__(self):
        super().__init__(FakeArm(["Idle"]))
        self.camera_candidates = [1]
        self.frame = np.full((240, 320, 3), (50, 125, 45), dtype=np.uint8)
        self.sample_time = 10.0
        self.sequence = 1

    def read_stream_sample(self, index, camera):
        return True, self.frame.copy(), self.sample_time, self.sequence


class FakeOverheadWindow:
    def __init__(self):
        self.opened = False
        self.frame_size = [320, 240]
        self.speed_passes = []
        self.calibration_fingerprint = ""
        self.model_id = "best_9"
        self.device_id = None

    def is_open(self):
        return self.opened

    def open(self, **kwargs):
        self.opened = True
        self.calibration_fingerprint = kwargs.get("calibration_fingerprint", "")
        self.model_id = kwargs.get("model_id", "best_9")
        self.device_id = kwargs["device_id"]
        return {"status": "opening", "camera_id": kwargs["camera_id"], "device_id": kwargs["device_id"]}

    def status(self, *, camera_id, device_id):
        if not self.opened:
            return {"status": "closed"}
        pixel = {"pixel_x": 100, "pixel_y": 110, "theta_deg": 0, "theta_usable": True,
                 "velocity_px_s": {"x": 100, "y": 0, "speed": 100}}
        return {"status": "running", "session_id": "test-session", "camera_id": camera_id,
                "device_id": device_id, "frame_size": self.frame_size,
                "background_ready": True, "frozen": False, "candidate_count": 1,
                "object_pixel": pixel,
                "recent_candidates": [{"sequence": i, "pixel": pixel} for i in range(6)]}

    def close(self):
        self.opened = False
        return {"closed": 1}

    def clear_records(self):
        if self.opened:
            raise ValueError("Close 08 first")
        return {"cleared": True}

    def events(self, *, camera_id, device_id):
        return {"session_id": "test-session", "frame_size": self.frame_size,
                "device_id": self.device_id, "model_id": self.model_id,
                "calibration_fingerprint": self.calibration_fingerprint,
                "speed_passes": self.speed_passes,
                "rows": [{"track_id": 1, "recorded_at_utc": "2026-10-01T00:00:00Z",
                          "class_name": "correction-tape", "defective": True,
                          "confidence": 0.9, "pixel_x": 100, "pixel_y": 110,
                          "theta_deg": 0, "theta_usable": True,
                          "velocity_px_s": {"x": 10, "y": 0, "speed": 10}}]}


class OverheadApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        model_dir = Path(self.directory.name) / "models"
        model_dir.mkdir()
        (model_dir / "best_9.pt").write_bytes(b"fake built-in model")
        self.hardware = SampleCamera()
        self.motion = FakeMotion()
        self.device_id = camera_device_id("@device-a")
        self.client = TestClient(create_app(
            store=FakeStore(self.directory.name), hardware=self.hardware,
            motion=self.motion, camera_catalog=FakeCameraCatalog(),
            project_root=Path(self.directory.name),
        ))
        self.client.post("/api/hardware/rescan", json={})

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_selected_device_identity_is_checked_before_sampling(self):
        response = self.client.get("/api/overhead/cameras/1/sample", params={"device_id": "wrong"})
        self.assertEqual(409, response.status_code)
        response = self.client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id})
        self.assertEqual(200, response.status_code)
        self.assertIsNone(response.json()["object"])
        self.assertEqual("uncalibrated", response.json()["calibration_status"])
        self.assertTrue(response.json()["image_data_url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual([], self.motion.dispatches)

    def test_calibration_is_bound_to_selected_device_and_frame_size(self):
        points = [
            {"pixel": [20, 20], "world_mm": [0, 0]},
            {"pixel": [300, 20], "world_mm": [280, 0]},
            {"pixel": [300, 220], "world_mm": [280, 200]},
            {"pixel": [20, 220], "world_mm": [0, 200]},
        ]
        saved = self.client.post("/api/overhead/cameras/1/calibration", json={
            "device_id": self.device_id, "frame_size": [320, 240], "points": points,
        })
        self.assertEqual(201, saved.status_code, saved.text)
        self.assertEqual("unvalidated", saved.json()["calibration_status"])
        background = self.client.post("/api/overhead/cameras/1/background", json={"device_id": self.device_id, "empty_belt_confirmed": True})
        self.assertEqual(200, background.status_code, background.text)
        box = cv2.boxPoints(((150, 110), (60, 24), 0)).astype(np.int32)
        cv2.fillConvexPoly(self.hardware.frame, box, (225, 225, 225))
        response = self.client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id})
        self.assertEqual("unvalidated", response.json()["calibration_status"])
        self.assertIsNotNone(response.json()["object"]["world"])
        self.hardware.frame = self.hardware.frame[:120]
        self.hardware.sequence += 1
        response = self.client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id})
        self.assertEqual("resolution_mismatch", response.json()["calibration_status"])
        self.assertIsNone(response.json()["object"])
        self.assertFalse(response.json()["background_ready"])

    def test_held_out_validation_reports_error_without_arm_motion(self):
        points = [
            {"pixel": [20, 20], "world_mm": [0, 0]},
            {"pixel": [300, 20], "world_mm": [280, 0]},
            {"pixel": [300, 220], "world_mm": [280, 200]},
            {"pixel": [20, 220], "world_mm": [0, 200]},
        ]
        self.client.post("/api/overhead/cameras/1/calibration", json={"device_id": self.device_id, "frame_size": [320, 240], "points": points})
        response = self.client.post("/api/overhead/cameras/1/validation", json={
            "device_id": self.device_id, "frame_size": [320, 240],
            "pixel": [160, 120], "expected_world_mm": [140, 100],
        })
        self.assertEqual(200, response.status_code, response.text)
        self.assertLess(response.json()["error_mm"], 0.01)
        self.assertEqual([], self.motion.dispatches)

    def test_speed_validation_requires_fresh_samples_and_compares_reference(self):
        points = [
            {"pixel": [20, 20], "world_mm": [0, 0]},
            {"pixel": [300, 20], "world_mm": [280, 0]},
            {"pixel": [300, 220], "world_mm": [280, 200]},
            {"pixel": [20, 220], "world_mm": [0, 200]},
        ]
        self.client.post("/api/overhead/cameras/1/calibration", json={"device_id": self.device_id, "frame_size": [320, 240], "points": points})
        early = self.client.post("/api/overhead/cameras/1/speed-validation", json={"device_id": self.device_id, "reference_speed_mm_s": 100})
        self.assertEqual(422, early.status_code)
        invalid = self.client.post("/api/overhead/cameras/1/speed-validation", json={"device_id": self.device_id, "reference_speed_mm_s": "fast"})
        self.assertEqual(422, invalid.status_code)
        self.client.post("/api/overhead/cameras/1/background", json={"device_id": self.device_id, "empty_belt_confirmed": True})
        for step in range(6):
            self.hardware.frame[:] = (50, 125, 45)
            box = cv2.boxPoints(((100 + step * 10, 110), (40, 20), 0)).astype(np.int32)
            cv2.fillConvexPoly(self.hardware.frame, box, (225, 225, 225))
            self.hardware.sample_time = 10 + step * 0.1
            self.hardware.sequence += 1
            self.client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id})
        result = self.client.post("/api/overhead/cameras/1/speed-validation", json={"device_id": self.device_id, "reference_speed_mm_s": 100})
        self.assertEqual(200, result.status_code, result.text)
        self.assertGreaterEqual(result.json()["sample_count"], 5)
        self.assertAlmostEqual(result.json()["mean_speed_mm_s"], 100, delta=1)
        self.assertAlmostEqual(result.json()["error_mm_s"], 0, delta=1)
        self.assertEqual([], self.motion.dispatches)
        self.hardware.frame[:] = (50, 125, 45)
        box = cv2.boxPoints(((290, 210), (40, 20), 0)).astype(np.int32)
        cv2.fillConvexPoly(self.hardware.frame, box, (225, 225, 225))
        self.hardware.sample_time += 0.1
        self.hardware.sequence += 1
        self.client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id})
        after_jump = self.client.post("/api/overhead/cameras/1/speed-validation", json={"device_id": self.device_id, "reference_speed_mm_s": 100})
        self.assertEqual(422, after_jump.status_code)

    def test_native_window_uses_telemetry_and_does_not_reopen_camera_for_calibration(self):
        window = FakeOverheadWindow()
        hardware = SampleCamera()
        hardware.read_stream_sample = lambda *_args: self.fail("API reopened camera owned by native window")
        with TestClient(create_app(store=FakeStore(self.directory.name), hardware=hardware,
                                   motion=FakeMotion(), camera_catalog=FakeCameraCatalog(),
                                   overhead_window_manager=window,
                                   project_root=Path(self.directory.name))) as client:
            client.post("/api/hardware/rescan", json={})
            opened = client.post("/api/overhead/window/open", json={"camera_id": 1, "device_id": self.device_id})
            self.assertEqual(201, opened.status_code, opened.text)
            before = client.get("/api/overhead/window/status", params={"camera_id": 1, "device_id": self.device_id})
            self.assertEqual("uncalibrated", before.json()["calibration_status"])
            self.assertIsNone(before.json()["object"]["world"])
            points = [
                {"pixel": [20, 20], "world_mm": [0, 0]},
                {"pixel": [300, 20], "world_mm": [280, 0]},
                {"pixel": [300, 220], "world_mm": [280, 200]},
                {"pixel": [20, 220], "world_mm": [0, 200]},
            ]
            saved = client.post("/api/overhead/cameras/1/calibration", json={
                "device_id": self.device_id, "frame_size": [320, 240], "points": points})
            self.assertEqual(201, saved.status_code, saved.text)
            after = client.get("/api/overhead/window/status", params={"camera_id": 1, "device_id": self.device_id})
            self.assertAlmostEqual(80, after.json()["object"]["world"]["x_mm"], delta=0.01)
            self.assertEqual(6, len(after.json()["recent_speed_samples"]))
            speed = client.post("/api/overhead/cameras/1/speed-validation", json={
                "device_id": self.device_id, "reference_speed_mm_s": 100})
            self.assertEqual(200, speed.status_code, speed.text)
            self.assertEqual(6, speed.json()["sample_count"])
            exported = client.get("/api/overhead/cameras/1/events.csv", params={"device_id": self.device_id})
            self.assertEqual(200, exported.status_code, exported.text)
            self.assertIn("correction-tape", exported.text)
            self.assertIn("test-session", exported.text)
            self.assertEqual(2, len(exported.text.strip().splitlines()))
            self.assertEqual(409, client.get("/api/overhead/cameras/1/sample", params={"device_id": self.device_id}).status_code)

    def test_completed_pass_compares_manual_distance_time_after_window_close(self):
        window = FakeOverheadWindow()
        points = [
            {"pixel": [20, 20], "world_mm": [0, 0]},
            {"pixel": [300, 20], "world_mm": [280, 0]},
            {"pixel": [300, 220], "world_mm": [280, 200]},
            {"pixel": [20, 220], "world_mm": [0, 200]},
        ]
        with TestClient(create_app(store=FakeStore(self.directory.name), hardware=SampleCamera(),
                                   motion=self.motion, camera_catalog=FakeCameraCatalog(),
                                   overhead_window_manager=window,
                                   project_root=Path(self.directory.name))) as client:
            client.post("/api/hardware/rescan", json={})
            saved = client.post("/api/overhead/cameras/1/calibration", json={
                "device_id": self.device_id, "frame_size": [320, 240], "points": points})
            self.assertEqual(201, saved.status_code, saved.text)
            self.assertEqual(201, client.post("/api/overhead/window/open", json={
                "camera_id": 1, "device_id": self.device_id}).status_code)
            window.speed_passes = [{
                "track_id": track_id, "class_name": "eraser",
                "started_at_utc": "2026-10-02T00:00:00+00:00", "too_long": False,
                "samples": [[i + 1, i * 0.1, 40 + 100 * i * 0.1, 80]
                            for i in range(9)],
            } for track_id in (7, 8)]
            client.post("/api/overhead/window/close", json={})
            status = client.get("/api/overhead/window/status", params={
                "camera_id": 1, "device_id": self.device_id})
            self.assertEqual(200, status.status_code, status.text)
            passes = status.json()["speed_passes"]
            self.assertEqual(2, len(passes))
            self.assertEqual(["ready", "ready"], [row["status"] for row in passes])
            self.assertAlmostEqual(100, passes[0]["speed_mm_s"], delta=0.1)
            payload = {"device_id": self.device_id, "pass_id": passes[0]["pass_id"],
                       "distance_mm": 200, "elapsed_s": 2}
            result = client.post("/api/overhead/cameras/1/speed-validation", json=payload)
            self.assertEqual(200, result.status_code, result.text)
            self.assertAlmostEqual(0, result.json()["error_mm_s"], delta=0.1)
            self.assertEqual(409, client.post("/api/overhead/cameras/1/speed-validation", json=payload).status_code)
            self.assertEqual(422, client.post("/api/overhead/cameras/1/speed-validation", json={
                **payload, "pass_id": "another-session:7"}).status_code)
            self.assertEqual(422, client.post("/api/overhead/cameras/1/speed-validation", json={
                **payload, "elapsed_s": 0}).status_code)
            second = client.post("/api/overhead/cameras/1/speed-validation", json={
                **payload, "pass_id": passes[1]["pass_id"]})
            self.assertEqual(200, second.status_code, second.text)
            self.assertEqual([], self.motion.dispatches)
            window.frame_size = [640, 480]
            mismatch = client.get("/api/overhead/window/status", params={
                "camera_id": 1, "device_id": self.device_id}).json()["speed_passes"]
            self.assertEqual("resolution_mismatch", mismatch[0]["reason"])
            window.frame_size = [320, 240]
            window.calibration_fingerprint = "old-calibration"
            changed = client.get("/api/overhead/window/status", params={
                "camera_id": 1, "device_id": self.device_id}).json()["speed_passes"]
            self.assertEqual("calibration_changed", changed[0]["reason"])

    def test_model_upload_mapping_selection_and_independent_resets(self):
        window = FakeOverheadWindow()
        with TestClient(create_app(store=FakeStore(self.directory.name), hardware=SampleCamera(),
                                   motion=FakeMotion(), camera_catalog=FakeCameraCatalog(),
                                   overhead_window_manager=window,
                                   project_root=Path(self.directory.name))) as client:
            client.post("/api/hardware/rescan", json={})
            with patch("robot_control_web.overhead_models.inspect_ultralytics_model",
                       return_value={"task": "detect", "classes": ["bottle", "scratch"]}):
                uploaded = client.post("/api/overhead/models/upload?filename=my.pt",
                                       content=b"trusted fake checkpoint").json()["model"]
            self.assertFalse(uploaded["mapping_ready"])
            model_id = uploaded["id"]
            waiting = client.post("/api/overhead/window/open", json={
                "camera_id": 1, "device_id": self.device_id, "model_id": model_id})
            self.assertEqual(422, waiting.status_code)
            configured = client.post(f"/api/overhead/models/{model_id}/mapping", json={"mapping": {
                "bottle": {"role": "product", "product": "瓶子"},
                "scratch": {"role": "defect"}}})
            self.assertTrue(configured.json()["model"]["mapping_ready"])
            opened = client.post("/api/overhead/window/open", json={
                "camera_id": 1, "device_id": self.device_id, "model_id": model_id})
            self.assertEqual(201, opened.status_code, opened.text)
            self.assertEqual(409, client.post("/api/overhead/window/clear-records", json={}).status_code)
            client.post("/api/overhead/window/close", json={})
            cleared = client.post("/api/overhead/window/clear-records", json={})
            self.assertEqual(200, cleared.status_code, cleared.text)
            self.assertTrue(cleared.json()["cleared"])

    def test_02_imports_01_markers_with_a_held_out_check(self):
        markers = [
            ("A", 20, 20, 0, 0), ("B", 300, 20, 280, 0),
            ("C", 300, 220, 280, 200), ("D", 20, 220, 0, 200),
            ("E", 160, 120, 145, 100),
        ]
        payload = {"camera_index": 1, "device_id": self.device_id,
                   "image_width": 320, "image_height": 240, "world_unit": "mm",
                   "marker_observations": [
                       {"id": name, "pixel_u": u, "pixel_v": v,
                        "world_x_mm": x, "world_y_mm": y}
                       for name, u, v, x, y in markers]}
        path = Path(self.directory.name) / camera_marker_filename(self.device_id)
        path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = self.client.get("/api/overhead/cameras/1/marker-records", params={"device_id": self.device_id})
        self.assertEqual(200, loaded.status_code, loaded.text)
        source = loaded.json()
        self.assertEqual(5, len(source["points"]))
        stale = self.client.post("/api/overhead/cameras/1/calibration/from-markers", json={
            "device_id": self.device_id, "source_sha256": "old", "holdout_id": "E"})
        self.assertEqual(409, stale.status_code)
        saved = self.client.post("/api/overhead/cameras/1/calibration/from-markers", json={
            "device_id": self.device_id, "source_sha256": source["source_sha256"],
            "holdout_id": "E"})
        self.assertEqual(201, saved.status_code, saved.text)
        self.assertAlmostEqual(5, saved.json()["validation"]["error_mm"], delta=0.01)
        calibration = self.client.get("/api/overhead/cameras/1/calibration", params={"device_id": self.device_id}).json()["calibration"]
        self.assertEqual(4, len(calibration["points"]))
        self.assertEqual("E", calibration["validations"][0]["marker_id"])
        self.assertEqual([], self.motion.dispatches)

    def test_02_requires_saved_01_marker_file(self):
        response = self.client.get("/api/overhead/cameras/1/marker-records", params={"device_id": self.device_id})
        self.assertEqual(404, response.status_code)


if __name__ == "__main__":
    unittest.main()
