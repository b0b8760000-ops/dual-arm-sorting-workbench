"""A native marker window must not make its camera disappear on rescan."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.test_initialization_api import (
    FakeArm, FakeCameraCatalog, FakeCameraWindowManager, FakeHardware, FakeMotion, FakeStore,
)


class MarkerWindow(FakeCameraWindowManager):
    opened = False

    def is_open(self):
        return self.opened


class CameraRescanGuardTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.arm = FakeArm(["Idle"])
        self.hardware = FakeHardware(self.arm)
        self.hardware.camera_candidates = [1, 2]
        self.hardware.rescan = Mock(wraps=self.hardware.rescan)
        self.catalog = FakeCameraCatalog()
        self.catalog.refresh = Mock(wraps=self.catalog.refresh)
        self.windows = MarkerWindow()
        self.client = TestClient(create_app(
            store=FakeStore(self.directory.name), hardware=self.hardware,
            motion=FakeMotion(), camera_catalog=self.catalog,
            camera_window_manager=self.windows, project_root=Path(self.directory.name),
        ))
        self.assertEqual(200, self.client.post("/api/hardware/rescan", json={}).status_code)
        self.hardware.rescan.reset_mock()
        self.catalog.refresh.reset_mock()

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_marker_window_blocks_rescan_without_losing_devices_or_arm_connection(self):
        self.windows.opened = True
        self.hardware.arm = self.arm
        # A second capture cannot read the camera already used by the marker window.
        self.hardware.camera_candidates = [1]
        response = self.client.post("/api/hardware/rescan", json={})

        self.assertEqual(409, response.status_code, response.text)
        self.assertIn("01", response.json()["detail"])
        self.hardware.rescan.assert_not_called()
        self.catalog.refresh.assert_not_called()
        self.assertIs(self.hardware.arm, self.arm)
        cameras = self.client.get("/api/status").json()["cameras"]
        self.assertEqual([1, 2], [camera["index"] for camera in cameras])
        self.assertEqual(0, self.windows.close_calls, "never close unsaved marker work automatically")

    def test_rescan_is_available_after_marker_window_closes(self):
        self.windows.opened = False
        response = self.client.post("/api/hardware/rescan", json={})

        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual([1, 2], [camera["index"] for camera in response.json()["cameras"]])
        self.hardware.rescan.assert_called_once()
