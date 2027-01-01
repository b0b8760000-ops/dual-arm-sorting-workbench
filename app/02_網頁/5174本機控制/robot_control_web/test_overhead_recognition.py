import unittest

import cv2
import numpy as np

from robot_control_web.overhead_recognition import associate_detections, CargoTracker, estimate_orientation


class RecognitionTests(unittest.TestCase):
    def test_defect_inside_product_is_one_defective_cargo(self):
        items, unmatched = associate_detections([
            {"class_name": "correction-tape", "confidence": 0.91, "xyxy": [20, 20, 100, 140]},
            {"class_name": "defect", "confidence": 0.83, "xyxy": [40, 55, 65, 85]},
        ])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["class_name"], "correction-tape")
        self.assertTrue(items[0]["defective"])
        self.assertEqual(items[0]["pixel_x"], 60)
        self.assertEqual(items[0]["pixel_y"], 80)
        self.assertEqual(unmatched, [])

    def test_orphan_defect_is_never_a_cargo_coordinate(self):
        items, unmatched = associate_detections([
            {"class_name": "defect", "confidence": 0.9, "xyxy": [20, 20, 40, 40]},
        ])
        self.assertEqual(items, [])
        self.assertEqual(len(unmatched), 1)

    def test_uploaded_model_class_roles_and_counts(self):
        mapping = {"bottle": {"role": "product", "product": "瓶子"},
                   "scratch": {"role": "defect"}, "unknown": {"role": "ignore"}}
        items, unmatched = associate_detections([
            {"class_name": "bottle", "confidence": .9, "xyxy": [20, 20, 100, 140]},
            {"class_name": "scratch", "confidence": .8, "xyxy": [40, 50, 60, 70]},
            {"class_name": "unknown", "confidence": .7, "xyxy": [1, 1, 10, 10]},
        ], mapping)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["class_name"], "瓶子")
        self.assertTrue(items[0]["defective"])
        self.assertEqual(unmatched, [])
        tracker = CargoTracker(min_hits=1)
        tracker.update(items, 1.0, 1)
        self.assertEqual(tracker.counts()["瓶子"], 1)

    def test_ng_whole_box_is_one_defective_tape_even_with_duplicate_good_box(self):
        items, unmatched = associate_detections([
            {"class_name": "correction-tape", "confidence": 0.7, "xyxy": [20, 20, 100, 140]},
            {"class_name": "NG-correcton-tape", "confidence": 0.85, "xyxy": [21, 21, 101, 141]},
            {"class_name": "defect", "confidence": 0.9, "xyxy": [40, 55, 65, 85]},
        ])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["class_name"], "correction-tape")
        self.assertTrue(items[0]["defective"])
        self.assertEqual(unmatched, [])

    def test_tracker_counts_one_cargo_and_rejects_a_large_jump(self):
        tracker = CargoTracker(min_hits=2, max_step_px=100)
        source = {"class_name": "eraser", "confidence": 0.9, "defective": False,
                  "pixel_y": 100, "theta_usable": False, "theta_deg": None,
                  "bounding_box": [10, 80, 40, 40]}
        a = tracker.update([{**source, "pixel_x": 30}], 1.0, 1)[0]
        b = tracker.update([{**source, "pixel_x": 50}], 1.1, 2)[0]
        self.assertEqual(a["track_id"], b["track_id"])
        self.assertEqual(tracker.counts()["eraser"], 1)
        self.assertEqual(len(tracker.rows()), 1)
        jump = tracker.update([{**source, "pixel_x": 300}], 1.2, 3)[0]
        self.assertNotEqual(jump["track_id"], b["track_id"])
        self.assertIsNone(jump["velocity_px_s"])

    def test_axis_smoothing_does_not_jump_at_90_degree_boundary(self):
        tracker = CargoTracker(min_hits=1)
        source = {"class_name": "eraser", "confidence": .9, "defective": False,
                  "pixel_x": 50, "pixel_y": 50, "theta_usable": True,
                  "bounding_box": [30, 30, 40, 40]}
        tracker.update([{**source, "theta_deg": 89}], 1.0, 1)
        second = tracker.update([{**source, "theta_deg": -89}], 1.1, 2)[0]
        self.assertGreater(abs(second["theta_deg"]), 80)
        self.assertEqual(second["theta_sample_count"], 2)

    def test_orientation_uses_whole_object_shape_and_rejects_square(self):
        frame = np.full((240, 320, 3), (50, 125, 45), dtype=np.uint8)
        polygon = cv2.boxPoints(((150, 110), (85, 28), 30)).astype(np.int32)
        cv2.fillConvexPoly(frame, polygon, (225, 225, 225))
        angle = estimate_orientation(frame, [90, 60, 210, 160])
        self.assertIsNotNone(angle)
        self.assertAlmostEqual(angle, 30, delta=8)
        frame[:] = (50, 125, 45)
        cv2.rectangle(frame, (130, 90), (170, 130), (225, 225, 225), -1)
        self.assertIsNone(estimate_orientation(frame, [120, 80, 180, 140]))


if __name__ == "__main__":
    unittest.main()
