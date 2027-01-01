import unittest

from robot_control_web.overhead_speed_pass import PassRecorder, summarize_speed_pass


IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]


def moving_pass(times=None, *, track_id=7):
    times = times or [i * 0.1 for i in range(9)]
    return {
        "track_id": track_id, "class_name": "eraser", "started_at_utc": "2026-10-02T00:00:00+00:00",
        "samples": [[i + 1, t, 20 + 100 * t, 50] for i, t in enumerate(times)],
        "too_long": False,
    }


class PassRecorderTests(unittest.TestCase):
    def test_keeps_ids_separate_and_finalizes_missing_track(self):
        recorder = PassRecorder()
        for i in range(6):
            items = [{"track_id": 1, "class_name": "eraser", "pixel_x": i * 10, "pixel_y": 10}]
            if i < 3:
                items.append({"track_id": 2, "class_name": "tape", "pixel_x": 80, "pixel_y": i * 3})
            recorder.update(items, i * 0.1, i + 1)
        recorder.update([], 1.4, 20)
        self.assertEqual({1, 2}, {row["track_id"] for row in recorder.completed})
        self.assertEqual(6, len(next(row for row in recorder.completed if row["track_id"] == 1)["samples"]))
        self.assertEqual(3, len(next(row for row in recorder.completed if row["track_id"] == 2)["samples"]))

    def test_long_pass_is_flagged_without_unbounded_samples(self):
        recorder = PassRecorder(max_seconds=0.3)
        for i in range(9):
            recorder.update([{"track_id": 1, "class_name": "eraser", "pixel_x": i, "pixel_y": 0}], i * 0.1, i + 1)
        recorder.finish()
        self.assertTrue(recorder.completed[0]["too_long"])
        self.assertLess(len(recorder.completed[0]["samples"]), 9)

    def test_closing_window_with_visible_object_marks_pass_interrupted(self):
        recorder = PassRecorder()
        for i in range(6):
            recorder.update([{"track_id": 1, "class_name": "eraser", "pixel_x": i * 10,
                              "pixel_y": 50}], i * 0.1, i + 1)
        recorder.finish()
        self.assertEqual("interrupted", summarize_speed_pass(IDENTITY, recorder.completed[0])["reason"])


class PassSummaryTests(unittest.TestCase):
    def test_constant_speed_reports_one_ready_pass(self):
        result = summarize_speed_pass(IDENTITY, moving_pass())
        self.assertEqual("ready", result["status"])
        self.assertAlmostEqual(100, result["speed_mm_s"], delta=0.05)
        self.assertAlmostEqual(100, result["vx_mm_s"], delta=0.05)
        self.assertAlmostEqual(0, result["vy_mm_s"], delta=0.05)
        self.assertEqual(9, result["frame_count"])
        self.assertGreater(result["speed_sample_count"], 0)

    def test_rejects_short_duplicate_gap_and_overlong(self):
        cases = [
            (moving_pass([0, 0.1, 0.2]), "too_few_frames"),
            (moving_pass([0, 0.03, 0.06, 0.09]), "too_short"),
            (moving_pass([0, 0.1, 0.2, 0.2, 0.3]), "non_monotonic"),
            (moving_pass([0, 0.1, 0.2, 0.3, 0.7, 0.8]), "frame_gap"),
        ]
        overlong = moving_pass()
        overlong["too_long"] = True
        cases.append((overlong, "too_long"))
        for record, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(reason, summarize_speed_pass(IDENTITY, record)["reason"])


if __name__ == "__main__":
    unittest.main()
