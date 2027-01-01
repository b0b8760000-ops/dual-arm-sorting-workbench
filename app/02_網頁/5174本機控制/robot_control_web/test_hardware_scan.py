import unittest
import numpy as np

from robot_control_web.hardware import HardwareManager, scan_cameras, _frame_has_decoder_corruption


class Frame:
    def __init__(self):
        self.copied = False

    def copy(self):
        copied = Frame()
        copied.copied = True
        return copied

    def mean(self):
        return 0.0


class FakeCamera:
    def __init__(self, opened=True, readable=True):
        self.opened = opened
        self.readable = readable
        self.released = False

    def isOpened(self):
        return self.opened

    def read(self):
        return self.readable, Frame() if self.readable else None

    def release(self):
        self.released = True


class RecordingCamera(FakeCamera):
    events = []

    def __init__(self, index):
        super().__init__()
        self.index = index
        RecordingCamera.events.append(("open", index))

    def read(self):
        RecordingCamera.events.append(("read", self.index))
        return super().read()


class SequencedCamera(FakeCamera):
    def __init__(self, frames):
        super().__init__()
        self.frames = list(frames)
        self.read_count = 0

    def read(self):
        frame = self.frames[min(self.read_count, len(self.frames) - 1)]
        self.read_count += 1
        return True, frame


class HardwareScanTests(unittest.TestCase):
    def test_dark_but_readable_camera_is_discovered(self):
        camera = FakeCamera()

        result = scan_cameras([4], lambda _index: camera)

        self.assertEqual([4], result)
        self.assertTrue(camera.released)

    def test_camera_without_frame_is_not_discovered(self):
        camera = FakeCamera(readable=False)

        self.assertEqual([], scan_cameras([4], lambda _index: camera))
        self.assertTrue(camera.released)

    def test_default_rescan_probes_noncontiguous_camera_index_four(self):
        attempted = []

        def factory(index):
            attempted.append(index)
            return FakeCamera(opened=index == 4)

        manager = HardwareManager(factory, lambda: [])
        result = manager.rescan()

        self.assertIn(4, attempted)
        self.assertEqual([4], result["cameras"])
        manager.close()

    def test_freeze_reuses_an_active_stream_handle(self):
        """Selecting a tile must not leave its freeze action waiting on a stale MJPEG client."""
        camera = FakeCamera()
        manager = HardwareManager(lambda _index: camera, lambda: [])
        manager.camera_candidates = [4]

        try:
            with manager.stream_camera(4):
                ok, frame = manager.freeze_camera_frame(4)
        finally:
            manager.close()

        self.assertTrue(ok)
        self.assertIsInstance(frame, Frame)

    def test_rescan_releases_probe_cameras_instead_of_holding_all_usb_streams(self):
        cameras = []

        def factory(_index):
            camera = FakeCamera()
            cameras.append(camera)
            return camera

        manager = HardwareManager(factory, lambda: [])

        try:
            result = manager.rescan(camera_indices=[4])

            self.assertEqual([4], result["cameras"])
            self.assertEqual(1, len(cameras))
            self.assertTrue(cameras[0].released, "rescan should not keep every USB camera streaming")
        finally:
            manager.close()

    def test_stream_and_freeze_reuse_persistent_capture_without_reopening_camera(self):
        cameras = []

        def factory(_index):
            camera = FakeCamera()
            cameras.append(camera)
            return camera

        manager = HardwareManager(factory, lambda: [])
        try:
            manager.camera_candidates = [4]

            with manager.stream_camera(4) as stream_camera:
                ok, frame = manager.read_stream_frame(4, stream_camera)
                frozen_ok, frozen_frame = manager.freeze_camera_frame(4)

            self.assertTrue(ok)
            self.assertIsInstance(frame, Frame)
            self.assertTrue(frozen_ok)
            self.assertIsInstance(frozen_frame, Frame)
            self.assertEqual(1, len(cameras), "stream/freeze should use the active single-camera stream")
            self.assertTrue(cameras[0].released, "closing the stream subscription should release the camera")
        finally:
            manager.close()

    def test_persistent_multi_camera_open_starts_all_cameras_before_first_read(self):
        RecordingCamera.events = []
        manager = HardwareManager(lambda index: RecordingCamera(index), lambda: [])
        manager.camera_candidates = [1, 2, 3, 4]

        try:
            manager._open_persistent_cameras([1, 2, 3, 4])
        finally:
            manager.close()

        first_read = next(index for index, event in enumerate(RecordingCamera.events) if event[0] == "read")
        self.assertEqual(
            [("open", 1), ("open", 2), ("open", 3), ("open", 4)],
            RecordingCamera.events[:first_read],
        )

    def test_rescan_with_explicit_camera_ids_probes_and_releases_each_camera_sequentially(self):
        RecordingCamera.events = []
        manager = HardwareManager(lambda index: RecordingCamera(index), lambda: [])

        try:
            result = manager.rescan(camera_indices=[1, 2, 3, 4])
        finally:
            manager.close()

        self.assertEqual([1, 2, 3, 4], result["cameras"])
        self.assertEqual(
            [("open", 1), ("read", 1), ("open", 2), ("read", 2), ("open", 3), ("read", 3), ("open", 4), ("read", 4)],
            RecordingCamera.events,
        )

    def test_rescan_does_not_start_a_background_multi_camera_capture_loop(self):
        manager = HardwareManager(lambda index: FakeCamera(), lambda: [])

        try:
            manager.rescan(camera_indices=[1, 2, 3, 4])

            self.assertEqual({}, manager._stream_cameras)
            self.assertIsNone(manager._camera_loop_thread)
        finally:
            manager.close()

    def test_persistent_capture_caches_a_frame_copy_not_the_mutable_capture_buffer(self):
        camera = FakeCamera()
        manager = HardwareManager(lambda _index: camera, lambda: [])

        try:
            manager.camera_candidates = [1]
            with manager.stream_camera(1) as entry:
                ok, frame = manager.read_stream_frame(1, entry)
        finally:
            manager.close()

        self.assertTrue(ok)
        self.assertTrue(frame.copied)

    def test_single_camera_open_skips_startup_black_frames_when_a_good_frame_arrives(self):
        black = np.zeros((720, 1280, 3), dtype=np.uint8)
        good = np.full((720, 1280, 3), 96, dtype=np.uint8)
        camera = SequencedCamera([black, good])
        manager = HardwareManager(lambda _index: camera, lambda: [])
        manager.camera_candidates = [1]
        manager._camera_startup_interval_seconds = 0

        try:
            with manager.stream_camera(1) as entry:
                ok, frame = entry.read_latest()
        finally:
            manager.close()

        self.assertTrue(ok)
        self.assertTrue(np.array_equal(good, frame))

    def test_detects_lower_band_decoder_corruption_without_rejecting_dark_frames(self):
        clean = np.full((720, 1280, 3), 96, dtype=np.uint8)
        corrupt = clean.copy()
        corrupt[610:, :] = 255
        corrupt[610::3, ::3] = 0

        self.assertTrue(_frame_has_decoder_corruption(corrupt))
        self.assertFalse(_frame_has_decoder_corruption(clean))
        self.assertFalse(_frame_has_decoder_corruption(np.zeros((720, 1280, 3), dtype=np.uint8)))

    def test_detects_flat_cyan_decoder_corruption_without_rejecting_dark_frames(self):
        corrupt = np.full((720, 1280, 3), [0, 255, 255], dtype=np.uint8)
        corrupt[:24, :320] = [96, 64, 48]

        self.assertTrue(_frame_has_decoder_corruption(corrupt))
        self.assertFalse(_frame_has_decoder_corruption(np.zeros((720, 1280, 3), dtype=np.uint8)))

    def test_persistent_capture_keeps_previous_good_frame_when_decoder_returns_corruption(self):
        good = np.full((720, 1280, 3), 96, dtype=np.uint8)
        corrupt = good.copy()
        corrupt[610:, :] = 255
        corrupt[610::3, ::3] = 0
        camera = SequencedCamera([good, corrupt])
        manager = HardwareManager(lambda _index: camera, lambda: [])

        try:
            manager.camera_candidates = [1]
            with manager.stream_camera(1) as entry:
                first_ok, first_frame = manager.read_stream_frame(1, entry)
                second_ok, second_frame = manager.read_stream_frame(1, entry)
        finally:
            manager.close()

        self.assertTrue(first_ok)
        self.assertTrue(second_ok)
        self.assertTrue(np.array_equal(first_frame, second_frame))


if __name__ == "__main__":
    unittest.main()
