import unittest

import cv2
import numpy as np

from robot_control_web.hardware import _PersistentCameraEntry
from robot_control_web.overhead_measurement import (
    SingleObjectTracker,
    detect_foreground_candidates,
    fit_plane_calibration,
    project_point,
    world_measurement,
)


class OverheadMeasurementTests(unittest.TestCase):
    def test_camera_cache_exposes_capture_sequence_with_frame(self):
        class Camera:
            def read(self):
                return True, np.zeros((10, 10, 3), dtype=np.uint8)

            def release(self):
                pass

        entry = _PersistentCameraEntry(1, Camera(), autostart=False)
        entry._read_once()
        ok, frame, captured_at, sequence = entry.read_latest_sample()
        self.assertTrue(ok)
        self.assertEqual(frame.shape, (10, 10, 3))
        self.assertGreater(captured_at, 0)
        self.assertEqual(sequence, 1)
        entry._read_once()
        self.assertEqual(entry.read_latest_sample()[3], 2)

    def test_green_belt_returns_one_object_center_and_axis(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[:] = (50, 125, 45)
        box = cv2.boxPoints(((150, 110), (60, 24), 30)).astype(np.int32)
        cv2.fillConvexPoly(frame, box, (225, 225, 225))
        found = detect_foreground_candidates(frame)
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0]["pixel_x"], 150, delta=3)
        self.assertAlmostEqual(found[0]["pixel_y"], 110, delta=3)
        self.assertAlmostEqual(found[0]["theta_deg"], 30, delta=7)
        self.assertTrue(found[0]["theta_usable"])

    def test_nearly_square_candidate_does_not_claim_an_angle(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[:] = (50, 125, 45)
        cv2.rectangle(frame, (100, 100), (135, 135), (225, 225, 225), -1)
        found = detect_foreground_candidates(frame)
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]["theta_usable"])

    def test_tracker_uses_capture_time_and_resets_after_a_gap(self):
        tracker = SingleObjectTracker()
        a = {"pixel_x": 100, "pixel_y": 50, "theta_deg": 0}
        b = {"pixel_x": 120, "pixel_y": 50, "theta_deg": 0}
        self.assertIsNone(tracker.update([a], 10.0, 1)["velocity_px_s"])
        self.assertAlmostEqual(tracker.update([b], 10.5, 2)["velocity_px_s"]["x"], 40)
        self.assertIsNone(tracker.update([b], 10.5, 2)["velocity_px_s"])
        self.assertIsNone(tracker.update([], 10.6, 3))
        self.assertIsNone(tracker.update([b], 10.8, 4)["velocity_px_s"])

    def test_tracker_rejects_multiple_candidates(self):
        tracker = SingleObjectTracker()
        self.assertIsNone(tracker.update([{"pixel_x": 10, "pixel_y": 20}, {"pixel_x": 100, "pixel_y": 20}], 1.0, 1))

    def test_four_point_calibration_maps_pixels_to_mm(self):
        points = [
            {"pixel": [10, 10], "world_mm": [0, 0]},
            {"pixel": [110, 10], "world_mm": [200, 0]},
            {"pixel": [110, 60], "world_mm": [200, 100]},
            {"pixel": [10, 60], "world_mm": [0, 100]},
        ]
        matrix, error = fit_plane_calibration(points)
        self.assertLess(error, 0.01)
        self.assertAlmostEqual(project_point(matrix, 60, 35)[0], 100, delta=0.01)
        self.assertAlmostEqual(project_point(matrix, 60, 35)[1], 50, delta=0.01)

    def test_world_speed_uses_projected_track_positions(self):
        matrix = [[2, 0, 0], [0, 3, 0], [0, 0, 1]]
        history = [[1 + i * 0.1, 20 + i * 5, 40] for i in range(5)]
        candidate = {"pixel_x": 40, "pixel_y": 40, "theta_deg": 0,
                     "theta_usable": True, "recent_positions": history,
                     "velocity_px_s": {"x": 50, "y": 0, "speed": 50}}
        world = world_measurement(matrix, candidate)
        self.assertAlmostEqual(world["velocity_mm_s"]["x"], 100, delta=0.1)
        self.assertAlmostEqual(world["velocity_mm_s"]["y"], 0, delta=0.1)


if __name__ == "__main__":
    unittest.main()
