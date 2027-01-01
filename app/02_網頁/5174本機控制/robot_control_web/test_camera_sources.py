import unittest
from queue import Queue
from unittest.mock import MagicMock, patch


class DirectShowCatalogTests(unittest.TestCase):
    def test_camera_device_available_checks_current_listing_not_saved_index(self):
        from robot_control_web.camera_sources import camera_device_available

        listing = '[dshow @ 1] "GENERAL WEBCAM" (video)\n[dshow @ 1]   Alternative name "@device_pnp_camera_b"'
        with patch("robot_control_web.camera_sources._directshow_listing", return_value=listing):
            self.assertTrue(camera_device_available("@device_pnp_camera_b"))
            self.assertFalse(camera_device_available("@device_pnp_camera_a"))

    def test_named_camera_exposes_decoder_time_without_changing_read_contract(self):
        from robot_control_web.camera_sources import FfmpegDirectShowCamera

        camera = FfmpegDirectShowCamera.__new__(FfmpegDirectShowCamera)
        camera._frames = Queue()
        frame = object()
        camera._frames.put((frame, 12.5, 4))
        self.assertEqual((True, frame, 12.5, 4), camera.read_sample())
        camera._frames.put((frame, 13.0, 5))
        self.assertEqual((True, frame), camera.read())

    def test_refresh_assigns_stable_ids_to_unique_device_paths(self):
        from robot_control_web.camera_sources import DirectShowCameraCatalog

        listing = '''
[dshow @ 1] "ASUS FHD webcam" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_3277&pid_0096&mi_00#internal#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-a#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-b#{guid}\\global"
'''
        opened = []
        catalog = DirectShowCameraCatalog(
            listing_provider=lambda: listing,
            camera_factory=lambda source: opened.append(source) or object(),
        )

        self.assertEqual([1, 2], catalog.refresh())
        self.assertEqual("GENERAL WEBCAM 1", catalog.label(1))
        self.assertEqual("GENERAL WEBCAM 2", catalog.label(2))
        catalog.open(2)

        self.assertIn("camera-b", opened[0].device_path)

    def test_refresh_keeps_only_external_webcam_indexes_for_multi_camera_workstation(self):
        from robot_control_web.camera_sources import DirectShowCameraCatalog

        listing = '''
[dshow @ 1] "ASUS FHD webcam" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_3277&pid_0096&mi_00#internal#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-a#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-b#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-c#{guid}\\global"
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-d#{guid}\\global"
'''
        catalog = DirectShowCameraCatalog(listing_provider=lambda: listing, camera_factory=lambda source: object())

        self.assertEqual([1, 2, 3, 4], catalog.refresh())
        self.assertEqual("GENERAL WEBCAM 1", catalog.label(1))
        self.assertEqual("GENERAL WEBCAM 4", catalog.label(4))

    def test_open_rejects_ids_not_seen_in_the_latest_scan(self):
        from robot_control_web.camera_sources import DirectShowCameraCatalog

        catalog = DirectShowCameraCatalog(listing_provider=lambda: "", camera_factory=lambda _source: object())
        catalog.refresh()

        with self.assertRaises(ValueError):
            catalog.open(0)

    def test_source_returns_the_directshow_identity_for_a_discovered_camera(self):
        from robot_control_web.camera_sources import DirectShowCameraCatalog

        listing = '''
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_camera_a"
'''
        catalog = DirectShowCameraCatalog(listing_provider=lambda: listing, camera_factory=lambda source: object())
        catalog.refresh()

        source = catalog.source(1)

        self.assertEqual(1, source.camera_id)
        self.assertEqual("GENERAL WEBCAM 1", source.label)
        self.assertEqual("@device_pnp_camera_a", source.device_path)

    def test_ffmpeg_command_uses_named_device_without_forcing_input_format(self):
        from robot_control_web.camera_sources import DirectShowCameraSource, _ffmpeg_dshow_command

        source = DirectShowCameraSource(0, "GENERAL WEBCAM 1", "@device_pnp_camera_path")

        command = _ffmpeg_dshow_command("ffmpeg.exe", source)

        self.assertNotIn("-video_size", command)
        self.assertNotIn("-framerate", command)
        self.assertEqual("video=@device_pnp_camera_path", command[command.index("-i") + 1])
        self.assertIn("-vf", command)
        self.assertIn("scale=1280", command[command.index("-vf") + 1])
        self.assertIn("fps=25", command[command.index("-vf") + 1])

    def test_default_camera_factory_uses_named_ffmpeg_directshow_capture(self):
        from robot_control_web.camera_sources import DirectShowCameraCatalog

        listing = '''
[dshow @ 1] "GENERAL WEBCAM" (video)
[dshow @ 1]   Alternative name "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-a#{guid}\\global"
'''

        opened = []

        class FakeNamedCamera:
            def __init__(self, source):
                opened.append(source)

        with patch("robot_control_web.camera_sources.FfmpegDirectShowCamera", FakeNamedCamera):
            catalog = DirectShowCameraCatalog(listing_provider=lambda: listing)
            catalog.refresh()
            catalog.open(1)

        self.assertEqual(1, opened[0].camera_id)
        self.assertEqual("@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-a#{guid}\\global", opened[0].device_path)

    def test_opencv_directshow_camera_uses_original_preview_settings(self):
        import cv2
        from robot_control_web.camera_sources import (
            DirectShowCameraSource,
            MULTI_CAMERA_PREVIEW_FPS,
            MULTI_CAMERA_PREVIEW_HEIGHT,
            MULTI_CAMERA_PREVIEW_WIDTH,
            OpenCvDirectShowCamera,
        )

        capture = MagicMock()
        with patch("cv2.VideoCapture", return_value=capture) as video_capture:
            OpenCvDirectShowCamera(DirectShowCameraSource(3, "GENERAL WEBCAM 3", "@device"))

        video_capture.assert_called_once_with(3, cv2.CAP_DSHOW)
        capture.set.assert_any_call(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        capture.set.assert_any_call(cv2.CAP_PROP_FRAME_WIDTH, MULTI_CAMERA_PREVIEW_WIDTH)
        capture.set.assert_any_call(cv2.CAP_PROP_FRAME_HEIGHT, MULTI_CAMERA_PREVIEW_HEIGHT)
        capture.set.assert_any_call(cv2.CAP_PROP_FPS, MULTI_CAMERA_PREVIEW_FPS)
        capture.set.assert_any_call(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.assertEqual(1280, MULTI_CAMERA_PREVIEW_WIDTH)
        self.assertEqual(720, MULTI_CAMERA_PREVIEW_HEIGHT)
        self.assertEqual(25, MULTI_CAMERA_PREVIEW_FPS)


if __name__ == "__main__":
    unittest.main()
