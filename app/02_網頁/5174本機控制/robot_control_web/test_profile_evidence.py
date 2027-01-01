import unittest

from robot_control_web.app import _profile_evidence_summary


class ProfileEvidenceSummaryTests(unittest.TestCase):
    def test_empty_or_garbage_camera_and_xy_records_do_not_count(self):
        summary = _profile_evidence_summary({
            "camera_calibrations": {"0": {}, "1": {"pixel_to_world_homography": [[1, 0], [0, 1]]}},
            "world_to_robot": {"formula": {"robot_x_mm": {"world_x_coefficient": "x"}}},
        })

        self.assertEqual(0, summary["camera_calibration_count"])
        self.assertFalse(summary["xy_registration_recorded"])

    def test_axis_mapping_requires_three_distinct_robot_axes(self):
        summary = _profile_evidence_summary({
            "axis_mapping": {"X": ["X", 1], "Y": ["X", -1], "Z": ["Z", 1]},
        })

        self.assertFalse(summary["axis_mapping_recorded"])

    def test_flag_only_height_layer_is_invalid_and_does_not_count(self):
        summary = _profile_evidence_summary({
            "height_layers": [{"measured": True, "validated": True}],
        })

        self.assertEqual(0, summary["height_layers"]["recorded_count"])
        self.assertEqual(0, summary["height_layers"]["measured_count"])
        self.assertEqual(0, summary["height_layers"]["validated_count"])
        self.assertTrue(summary["height_layers"]["invalid"])

    def test_malformed_evidence_is_reported_without_raising(self):
        summary = _profile_evidence_summary({
            "camera_calibrations": ["not-a-mapping"],
            "axis_mapping": {"X": ["Y", 1]},
            "world_to_robot": "not-a-mapping",
            "height_layers": [None, {"measured": True, "validated": True}],
            "teaching_points": {"points": [{"id": "V1"}, {"id": "V1"}, None]},
        })

        self.assertEqual(0, summary["camera_calibration_count"])
        self.assertFalse(summary["axis_mapping_recorded"])
        self.assertFalse(summary["xy_registration_recorded"])
        self.assertEqual(0, summary["height_layers"]["recorded_count"])
        self.assertTrue(summary["height_layers"]["invalid"])
        self.assertEqual(0, summary["teaching_point_count"])
        self.assertTrue(summary["teaching_points_invalid"])
        self.assertEqual("locked", summary["dynamic_pick"])


if __name__ == "__main__":
    unittest.main()
