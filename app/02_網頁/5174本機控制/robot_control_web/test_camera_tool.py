import base64
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import numpy as np

from robot_control_web.camera_profile import camera_device_id
from robot_control_web.camera_tool import camera_tool_payload
from robot_control_web.dynamic_pick_runner import cloud_log_status, presentation
from robot_control_web.hardware import HardwareManager


class CameraToolTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"camera": {"device_id": "camera-one"}, "lanes": []}), encoding="utf-8")
        self.cameras = [{"index": 3, "device_id": "camera-one"}]
        self.peek = Mock(return_value=(False, None, 0, 0))
        self.jpeg = b"\xff\xd8fixture\xff\xd9"
        self.encode = Mock(return_value=self.jpeg)

    def get(self, device_id="camera-one", *, dynamic_running=False):
        return camera_tool_payload(device_id, project_root=self.root, config_path=self.config,
                                   cameras=self.cameras, peek=self.peek, encode=self.encode,
                                   calibration_for=lambda _device: None, dynamic_running=dynamic_running)

    def test_operating_main_camera_and_unknown_device_never_peek(self):
        self.assertEqual(self.get(dynamic_running=True)["status"], "owned_by_dynamic")
        self.assertEqual(self.get("unknown")["status"], "unknown_camera")
        self.peek.assert_not_called()
        self.encode.assert_not_called()

    def test_missing_stream_does_not_open_or_encode(self):
        self.assertEqual(self.get()["status"], "no_shared_frame")
        self.encode.assert_not_called()
        factory = Mock(side_effect=AssertionError("must not open"))
        hardware = HardwareManager(factory, lambda: [])
        self.assertEqual(hardware.peek_stream_sample(3, device_id="camera-one"), (False, None, 0.0, 0))
        factory.assert_not_called()

    def test_cache_rejects_a_reassigned_scan_index(self):
        hardware = HardwareManager(Mock(side_effect=AssertionError("must not open")), lambda: [])
        sample = (True, object(), 4.0, 7)
        entry = Mock()
        entry.camera.device_path = "pnp-device-from-first-scan"
        entry.read_latest_sample.return_value = sample
        hardware._stream_cameras[3] = entry
        self.assertEqual(hardware.peek_stream_sample(3, device_id=camera_device_id("replacement")),
                         (False, None, 0.0, 0))
        entry.read_latest_sample.assert_not_called()
        self.assertEqual(hardware.peek_stream_sample(3, device_id=camera_device_id(entry.camera.device_path)), sample)
        entry.read_latest_sample.assert_called_once_with()

    def test_cached_frame_has_its_own_capture_time_and_dimensions(self):
        self.peek.return_value = (True, np.zeros((32, 64, 3)), time.monotonic() - 0.25, 21)
        result = self.get()
        self.assertEqual(result["status"], "shared_frame")
        self.assertEqual(result["frame"]["frame_size"], [64, 32])
        self.assertEqual(result["frame"]["sequence"], 21)
        self.assertAlmostEqual(result["frame"]["captured_at"], time.time() - 0.25, delta=0.5)
        self.peek.return_value = (True, np.zeros((32, 64, 3)), time.monotonic() - 3, 21)
        self.assertEqual(self.get()["status"], "stale_frame")
        self.assertEqual(self.encode.call_count, 1)

    def test_item_evidence_is_a_cropped_file_with_saved_time_only(self):
        self.assertEqual(self.get("item-evidence")["status"], "no_item_evidence")
        folder = self.root / "debug_items" / "session"
        folder.mkdir(parents=True)
        image = folder / "test.jpg"
        image.write_bytes(self.jpeg)
        result = self.get("item-evidence")
        self.assertEqual(result["status"], "item_evidence")
        self.assertIsNone(result["frame"]["captured_at"])
        self.assertIsNone(result["frame"]["frame_size"])
        self.assertAlmostEqual(result["frame"]["saved_at"], image.stat().st_mtime, places=5)
        self.assertEqual(base64.b64decode(result["frame"]["image_data_url"].split(",")[1]), self.jpeg)
        self.peek.assert_not_called()


class MonitorTelemetryTest(unittest.TestCase):
    def test_separates_arm_states_and_counts_with_logged_arm_identity(self):
        arm = [
            {"t": 1, "text": "[right] 狀態=下降吸取 ID=5"},
            {"t": 2, "text": "[left] 狀態=等待到達 ID=7"},
            {"t": 3, "text": "[right] L4 eraser → picked ID=5 EID=a-5"},
            {"t": 4, "text": "[left] L2 correction-tape → missed too_late ID=7 EID=a-7"},
        ]
        show = presentation([], arm, "live")
        self.assertEqual(show["arms_by_id"]["right"]["state"], "下降吸取")
        self.assertEqual(show["arms_by_id"]["left"]["item_id"], "7")
        self.assertEqual(show["arms_by_id"]["left"]["missed"], 1)
        self.assertEqual(show["events"][0]["arm_id"], "left")
        self.assertEqual(show["boxes_by_arm"], {"right": {"eraser": 1}})
        self.assertEqual(presentation([], arm, "dry")["boxes_by_arm"], {})

    def test_cloud_status_only_exposes_startup_and_failure_evidence(self):
        vision = [{"t": 1, "text": "鏡頭已開啟（1280x720），辨識畫面在桌面視窗。會上傳 Render。"},
                  {"t": 2, "text": "[Render 網路異常] 第 1 次：example"}]
        arm = [{"t": 3, "text": "[網頁回傳失敗] HTTP 500: example"}]
        self.assertEqual(cloud_log_status([], []), {"vision_upload_enabled": None, "last_problem_at": None})
        self.assertEqual(cloud_log_status(vision, arm), {"vision_upload_enabled": True, "last_problem_at": 3})


if __name__ == "__main__":
    unittest.main()
