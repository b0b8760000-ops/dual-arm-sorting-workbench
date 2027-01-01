import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from robot_control_web.camera_profile import camera_marker_filename
from robot_control_web.overhead_marker_import import build_calibration_from_markers, read_marker_source


class MarkerImportTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.device_id = "abc123"
        self.path = self.root / camera_marker_filename(self.device_id)
        self.markers = [
            {"id": "A", "pixel_u": 20, "pixel_v": 20, "world_x_mm": 0, "world_y_mm": 0},
            {"id": "B", "pixel_u": 300, "pixel_v": 20, "world_x_mm": 280, "world_y_mm": 0},
            {"id": "C", "pixel_u": 300, "pixel_v": 220, "world_x_mm": 280, "world_y_mm": 200},
            {"id": "D", "pixel_u": 20, "pixel_v": 220, "world_x_mm": 0, "world_y_mm": 200},
            {"id": "E", "pixel_u": 160, "pixel_v": 120, "world_x_mm": 145, "world_y_mm": 100},
        ]
        self.write()

    def tearDown(self):
        self.directory.cleanup()

    def write(self, **overrides):
        payload = {"camera_index": 2, "device_id": self.device_id,
                   "image_width": 320, "image_height": 240, "world_unit": "mm",
                   "marker_observations": self.markers}
        payload.update(overrides)
        self.path.write_text(json.dumps(payload), encoding="utf-8")

    def test_rejects_legacy_or_wrong_camera_identity(self):
        for wrong in (None, "different"):
            self.write(device_id=wrong)
            with self.assertRaisesRegex(ValueError, "device identity"):
                read_marker_source(self.root, 2, self.device_id)
        self.write(camera_index=4)
        self.assertEqual(4, read_marker_source(self.root, 2, self.device_id)["saved_camera_index"])

    def test_held_out_marker_is_not_used_for_fitting(self):
        source = read_marker_source(self.root, 2, self.device_id)
        record = build_calibration_from_markers(source, "E")
        self.assertEqual(4, len(record["points"]))
        self.assertEqual([160, 120], record["validations"][0]["pixel"])
        self.assertAlmostEqual(5, record["validations"][0]["error_mm"], delta=0.01)

    def test_five_markers_and_valid_holdout_are_required(self):
        self.markers = self.markers[:4]
        self.write()
        source = read_marker_source(self.root, 2, self.device_id)
        with self.assertRaisesRegex(ValueError, "five"):
            build_calibration_from_markers(source, "D")
        self.markers = self.markers + [{"id": "E", "pixel_u": 160, "pixel_v": 120,
                                        "world_x_mm": 140, "world_y_mm": 100}]
        self.write()
        source = read_marker_source(self.root, 2, self.device_id)
        with self.assertRaisesRegex(ValueError, "holdout"):
            build_calibration_from_markers(source, "missing")


if __name__ == "__main__":
    unittest.main()
