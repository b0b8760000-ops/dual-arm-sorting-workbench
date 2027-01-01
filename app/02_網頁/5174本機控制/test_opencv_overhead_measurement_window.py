import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from opencv_overhead_measurement_window import window_velocity, write_telemetry


class WindowVelocityTests(unittest.TestCase):
    def test_fits_motion_over_multiple_frames(self):
        samples = [(10 + i * 0.1, 100 + i * 10 + jitter, 50 + jitter)
                   for i, jitter in enumerate([0, 1, -1, 1, -1, 0])]
        velocity = window_velocity(samples)
        self.assertAlmostEqual(100, velocity["x"], delta=2)
        self.assertAlmostEqual(0, velocity["y"], delta=2)

    def test_short_or_duplicate_interval_has_no_speed(self):
        self.assertIsNone(window_velocity([(1, 0, 0), (1.03, 1, 0), (1.06, 2, 0)]))
        self.assertIsNone(window_velocity([(1, 0, 0)] * 5))


class TelemetryWriteTests(unittest.TestCase):
    def test_replace_retries_after_temporary_access_denial(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "overhead_live.json"
            path.write_text('{"status":"old"}', encoding="utf-8")
            original_replace = Path.replace
            attempts = 0

            def deny_once(source, target):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise PermissionError(5, "Access is denied")
                return original_replace(source, target)

            with patch.object(Path, "replace", autospec=True, side_effect=deny_once):
                with patch("opencv_overhead_measurement_window.time.sleep"):
                    self.assertTrue(write_telemetry(path, {"status": "running"}))

            self.assertEqual(attempts, 2)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "running"})

    def test_persistent_access_denial_keeps_previous_telemetry(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "overhead_live.json"
            path.write_text('{"status":"old"}', encoding="utf-8")

            with patch.object(Path, "replace", side_effect=PermissionError(5, "Access is denied")):
                with patch("opencv_overhead_measurement_window.time.sleep"):
                    self.assertFalse(write_telemetry(path, {"status": "running"}))

            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "old"})


if __name__ == "__main__":
    unittest.main()
