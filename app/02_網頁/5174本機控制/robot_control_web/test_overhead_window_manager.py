import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from robot_control_web.overhead_window_manager import OverheadWindowManager


class OverheadWindowManagerTests(unittest.TestCase):
    def test_selected_model_and_class_mapping_reach_native_window(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "uploaded.pt"
            model.write_bytes(b"model")
            (root / "opencv_overhead_measurement_window.py").write_text("", encoding="utf-8")
            python = root / "python.exe"
            python.write_bytes(b"python")
            manager = OverheadWindowManager(python_executable=str(python))
            process = MagicMock()
            process.poll.return_value = None
            mapping = {"bottle": {"role": "product", "product": "瓶子"}}
            with patch("robot_control_web.overhead_window_manager.camera_device_available", return_value=True):
                with patch("robot_control_web.overhead_window_manager.subprocess.Popen", return_value=process) as spawned:
                    manager.open(camera_id=1, device_id="camera-a", device_path="@device_a",
                                 label="Recognition", project_root=root, model_path=model,
                                 class_mapping=mapping, model_id="user_model",
                                 calibration_fingerprint="calibration-hash")
            arguments = spawned.call_args.args[0]
            self.assertEqual(str(model), arguments[arguments.index("--model-path") + 1])
            self.assertEqual("user_model", arguments[arguments.index("--model-id") + 1])
            self.assertEqual("calibration-hash", arguments[arguments.index("--calibration-fingerprint") + 1])
            mapping_file = Path(arguments[arguments.index("--mapping") + 1])
            self.assertEqual(mapping, json.loads(mapping_file.read_text(encoding="utf-8")))
            manager.close()
            self.assertFalse(mapping_file.exists())

    def test_clear_records_only_removes_current_session_after_close(self):
        with TemporaryDirectory() as directory:
            events = Path(directory) / "session.json"
            events.write_text('{"session_id":"one","rows":[{"track_id":1}],'
                              '"speed_passes":[{"track_id":1,"samples":[]}]}', encoding="utf-8")
            manager = OverheadWindowManager()
            manager._last_events = (1, "camera-a", "one", events)
            self.assertEqual(1, len(manager.events(camera_id=1, device_id="camera-a")["rows"]))
            self.assertEqual(1, len(manager.events(camera_id=1, device_id="camera-a")["speed_passes"]))
            self.assertTrue(manager.clear_records()["cleared"])
            self.assertFalse(events.exists())
            self.assertEqual([], manager.events(camera_id=1, device_id="camera-a")["rows"])

    def test_disconnected_saved_camera_fails_before_spawning_window(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "models").mkdir()
            (root / "models" / "best_9.pt").write_bytes(b"model")
            (root / "opencv_overhead_measurement_window.py").write_text("", encoding="utf-8")
            python = root / "python.exe"
            python.write_bytes(b"python")
            manager = OverheadWindowManager(python_executable=str(python))
            with patch("robot_control_web.overhead_window_manager.camera_device_available", return_value=False):
                with patch("robot_control_web.overhead_window_manager.subprocess.Popen") as spawned:
                    with self.assertRaisesRegex(RuntimeError, "no longer connected"):
                        manager.open(camera_id=1, device_id="old-device", device_path="@device_old",
                                     label="Recognition", project_root=root)
                    spawned.assert_not_called()


if __name__ == "__main__":
    unittest.main()
