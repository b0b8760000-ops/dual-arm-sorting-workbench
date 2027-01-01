import json
import tempfile
import unittest
from pathlib import Path

from robot_control_web.camera_profile import CameraProfileStore, camera_device_id
from robot_control_web.camera_sources import DirectShowCameraSource


class CameraProfileStoreTests(unittest.TestCase):
    def test_camera_device_id_is_stable_for_the_directshow_path(self):
        path = "@device_pnp_\\\\?\\usb#vid_1b3f&pid_2247&mi_00#camera-a#{guid}\\global"

        self.assertEqual(camera_device_id(path), camera_device_id(path))
        self.assertNotEqual(camera_device_id(path), camera_device_id(path + "-other"))

    def test_enrich_detected_camera_uses_custom_name_and_keeps_device_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = CameraProfileStore(Path(temp_dir))
            source = DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a")
            device_id = camera_device_id("@device-a")

            store.update_display_name(device_id, "右側抓取鏡頭")
            camera = store.enrich(source)

        self.assertEqual("右側抓取鏡頭", camera["label"])
        self.assertEqual("右側抓取鏡頭", camera["display_name"])
        self.assertEqual("GENERAL WEBCAM 1", camera["raw_label"])
        self.assertEqual(device_id, camera["device_id"])
        self.assertEqual("@device-a", camera["device_path"])
        self.assertEqual(1, camera["last_opencv_index"])
        self.assertEqual({"fourcc": "MJPG", "width": 1280, "height": 720, "fps": 25}, camera["settings"])

    def test_update_display_name_persists_to_camera_profile_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = CameraProfileStore(Path(temp_dir))
            store.update_display_name("device-1", "左側校正鏡頭")
            payload = json.loads((Path(temp_dir) / "camera_profile.json").read_text(encoding="utf-8"))

        self.assertEqual("左側校正鏡頭", payload["devices"]["device-1"]["display_name"])


if __name__ == "__main__":
    unittest.main()
