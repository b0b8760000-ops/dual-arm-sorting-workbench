import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from robot_control_web.camera_sources import DirectShowCameraSource
from robot_control_web.camera_window_manager import CameraWindowManager


class FakeProcess:
    def poll(self):
        return None


class CameraWindowManagerTests(unittest.TestCase):
    def test_open_writes_marker_records_file_not_homography_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            (project_root / "opencv_camera_marker_window.py").write_text("# script", encoding="utf-8")
            (project_root / "robot_control_web").mkdir()
            manager = CameraWindowManager(python_executable="python")

            with patch("subprocess.Popen", return_value=FakeProcess()) as popen:
                manager.open([1], project_root=project_root, labels={1: "GENERAL WEBCAM 1"})

        command = popen.call_args.args[0]
        output_index = command.index("--output") + 1
        self.assertTrue(command[output_index].endswith("camera_1_marked_points.json"))

    def test_open_selected_cameras_in_one_grid_window_process(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            (project_root / "opencv_camera_marker_window.py").write_text("# script", encoding="utf-8")
            (project_root / "robot_control_web").mkdir()
            manager = CameraWindowManager(python_executable="python")

            sources = {
                1: DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-left"),
                3: DirectShowCameraSource(3, "GENERAL WEBCAM 3", "@device-right"),
            }
            with patch("subprocess.Popen", return_value=FakeProcess()) as popen:
                manager.open(
                    [1, 3], project_root=project_root,
                    labels={1: "GENERAL WEBCAM 1", 3: "GENERAL WEBCAM 3"},
                    sources=sources,
                )

        self.assertEqual(1, popen.call_count)
        command = popen.call_args.args[0]
        self.assertIn("--sources-json", command)
        sources_payload = json.loads(command[command.index("--sources-json") + 1])
        self.assertEqual("@device-left", sources_payload[0]["device_path"])
        self.assertEqual("@device-right", sources_payload[1]["device_path"])
        self.assertNotIn("--window-x", command)


if __name__ == "__main__":
    unittest.main()
