import unittest

import numpy as np

from robot_control_web.camera_sources import DirectShowCameraSource


class FakeCamera:
    def __init__(self, opened=True, frames=None):
        self._opened = opened
        self._frames = list(frames or [])
        self.released = False

    def isOpened(self):
        return self._opened

    def read(self):
        if self._frames:
            return True, self._frames.pop(0)
        return False, None

    def release(self):
        self.released = True


class CameraOpenValidatorTests(unittest.TestCase):
    def test_distinct_readable_cameras_pass_and_release_handles(self):
        from robot_control_web.camera_open_validator import CameraOpenValidator

        frame_a = np.full((720, 1280, 3), 25, dtype=np.uint8)
        frame_b = np.full((720, 1280, 3), 225, dtype=np.uint8)
        cameras = {
            1: FakeCamera(frames=[frame_a]),
            2: FakeCamera(frames=[frame_b]),
        }
        sources = {
            1: DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a"),
            2: DirectShowCameraSource(2, "GENERAL WEBCAM 2", "@device-b"),
        }
        validator = CameraOpenValidator(lambda camera_id: sources[camera_id], lambda source: cameras[source.camera_id])

        result = validator.validate([1, 2])

        self.assertTrue(result["ok"])
        self.assertEqual([], result["issues"])
        self.assertEqual([1, 2], [camera["camera_id"] for camera in result["cameras"]])
        self.assertTrue(cameras[1].released)
        self.assertTrue(cameras[2].released)

    def test_unreadable_camera_is_reported_as_a_blocking_issue(self):
        from robot_control_web.camera_open_validator import CameraOpenValidator, CameraValidationError

        source = DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a")
        camera = FakeCamera(frames=[])
        validator = CameraOpenValidator(lambda _camera_id: source, lambda _source: camera)

        with self.assertRaises(CameraValidationError) as context:
            validator.validate([1])

        self.assertEqual("camera_validation_failed", context.exception.code)
        self.assertEqual(1, context.exception.report["issues"][0]["camera_id"])
        self.assertEqual("no_frame", context.exception.report["issues"][0]["code"])
        self.assertTrue(camera.released)

    def test_black_warmup_frames_do_not_block_when_a_later_frame_is_valid(self):
        from robot_control_web.camera_open_validator import CameraOpenValidator

        black = np.zeros((720, 1280, 3), dtype=np.uint8)
        valid = np.full((720, 1280, 3), 80, dtype=np.uint8)
        source = DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a")
        camera = FakeCamera(frames=[black, black.copy(), valid])
        validator = CameraOpenValidator(lambda _camera_id: source, lambda _source: camera)

        result = validator.validate([1])

        self.assertTrue(result["ok"])
        self.assertEqual([], result["issues"])

    def test_all_black_frames_warn_but_do_not_block_opening(self):
        from robot_control_web.camera_open_validator import CameraOpenValidator

        black = np.zeros((720, 1280, 3), dtype=np.uint8)
        source = DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a")
        camera = FakeCamera(frames=[black, black.copy(), black.copy()])
        validator = CameraOpenValidator(lambda _camera_id: source, lambda _source: camera)

        result = validator.validate([1])

        self.assertTrue(result["ok"])
        self.assertEqual([], result["issues"])
        self.assertEqual("black_frame", result["warnings"][0]["code"])

    def test_duplicate_frames_are_reported_before_opening_the_grid_window(self):
        from robot_control_web.camera_open_validator import CameraOpenValidator, CameraValidationError

        frame = np.full((720, 1280, 3), 120, dtype=np.uint8)
        cameras = {
            1: FakeCamera(frames=[frame.copy()]),
            2: FakeCamera(frames=[frame.copy()]),
        }
        sources = {
            1: DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a"),
            2: DirectShowCameraSource(2, "GENERAL WEBCAM 2", "@device-b"),
        }
        validator = CameraOpenValidator(lambda camera_id: sources[camera_id], lambda source: cameras[source.camera_id])

        with self.assertRaises(CameraValidationError) as context:
            validator.validate([1, 2])

        issue = context.exception.report["issues"][0]
        self.assertEqual("duplicate_frame", issue["code"])
        self.assertEqual([1, 2], issue["camera_ids"])


if __name__ == "__main__":
    unittest.main()
