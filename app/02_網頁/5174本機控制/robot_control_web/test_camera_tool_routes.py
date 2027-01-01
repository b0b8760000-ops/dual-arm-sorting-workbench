from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.camera_profile import camera_device_id
from robot_control_web.camera_sources import DirectShowCameraSource
from robot_control_web.hardware import HardwareManager
from robot_control_web.test_initialization_api import FakeStore


def forbidden(*args, **kwargs):
    raise AssertionError("test must not access a real device")


class FakeCatalog:
    device = DirectShowCameraSource(3, "test cam", "test-path")
    open = staticmethod(forbidden)

    def refresh(self):
        return [self.device.camera_id]

    def source(self, index):
        if index != self.device.camera_id:
            raise ValueError("unknown camera")
        return self.device


class FakeSharedHardware(HardwareManager):
    def __init__(self):
        super().__init__(forbidden, lambda: [], arm_factory=forbidden)
        self.events = []

    def rescan(self, camera_indices):
        return {"cameras": camera_indices, "ports": []}

    @contextmanager
    def stream_camera(self, index):
        self.events.append(("open", index))
        try:
            yield iter([(True, object()), (False, None)])
        finally:
            self.events.append(("close", index))

    def read_stream_frame(self, index, camera):
        return next(camera)


class CameraToolRouteTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "project" / "web" / "5174"
        root.mkdir(parents=True)
        self.hardware = FakeSharedHardware()
        self.device_id = camera_device_id(FakeCatalog.device.device_path)
        self.client = TestClient(create_app(project_root=root, store=FakeStore(root / "store"),
                                            hardware=self.hardware, camera_catalog=FakeCatalog(),
                                            frame_encoder=lambda _frame: b"test-jpeg"))
        self.addCleanup(self.client.close)
        response = self.client.post("/api/hardware/rescan", json={})
        self.assertEqual(response.status_code, 200, response.text)

    def test_readonly_tool_status_never_acquires_video_lease(self):
        response = self.client.get(f"/api/studio/camera-tool/{self.device_id}")
        self.assertEqual(response.json()["status"], "no_shared_frame")
        self.assertEqual(self.hardware.events, [])

    def test_opt_in_stream_acquires_one_lease_and_validates_identity(self):
        endpoint = "/api/cameras/3/stream"
        self.assertEqual(self.client.get(endpoint, params={"device_id": "replacement"}).status_code, 409)
        self.assertEqual(self.hardware.events, [])
        response = self.client.get(endpoint, params={"device_id": self.device_id})
        self.assertIn(b"test-jpeg", response.content)
        self.assertEqual(self.hardware.events, [("open", 3), ("close", 3)])

    def test_dynamic_start_between_response_and_stream_prevents_a_lease(self):
        endpoint = "/api/cameras/3/stream"
        with patch("robot_control_web.app.DynamicPickRunner.busy", side_effect=[False, True]):
            response = self.client.get(endpoint, params={"device_id": self.device_id})
        self.assertEqual(response.content, b"")
        self.assertEqual(self.hardware.events, [])


if __name__ == "__main__":
    unittest.main()
