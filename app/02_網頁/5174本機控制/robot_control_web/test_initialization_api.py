import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace

from robot_control_web.initialization import InitializationService, InitializationSafetyError
from robot_control_web.hardware import HardwareManager
from robot_control_web.motion import MotionLockedError, MotionService
from robot_control_web.camera_profile import camera_device_id
from robot_control_web.camera_sources import DirectShowCameraSource

try:
    from robot_control_web.app import create_app
except ModuleNotFoundError as error:
    if error.name != "fastapi":
        raise
    create_app = None


class FakeHardware:
    def __init__(self, arm):
        self._arm = arm
        self.arm = None
        self.camera = None
        self.faulted = False
        self.connected_ports = []
        self.camera_candidates = []

    def connect_arm(self, port):
        self.connected_ports.append(port)
        self.arm = self._arm
        return self.arm

    def rescan(self):
        self.arm = None
        return {"cameras": list(self.camera_candidates), "ports": []}

    def close(self, force=False):
        self.arm = None

    @contextmanager
    def stream_camera(self, index):
        yield self

    def read_stream_frame(self, index, camera):
        import numpy as np
        return True, np.zeros((2, 2, 3), dtype=np.uint8)


class FakeMotion:
    def __init__(self):
        self.audit_events = []
        self.dispatches = []

    @contextmanager
    def rescan_guard(self):
        yield

    @contextmanager
    def controller_command_guard(self):
        yield

    def send_joint_pose(self, *args):
        self.dispatches.append(("joint", args))

    def safe_world_approach(self, *args):
        self.dispatches.append(("world", args))

    def safe_raw_cartesian(self, *args):
        self.dispatches.append(("raw", args))


class FakeCameraWindowManager:
    def __init__(self):
        self.open_calls = []
        self.close_calls = 0

    def open(self, camera_ids, *, project_root, labels, sources=None):
        self.open_calls.append((list(camera_ids), Path(project_root), dict(labels), dict(sources or {})))
        return [{"camera_id": camera_id, "label": labels[camera_id], "status": "opening"} for camera_id in camera_ids]

    def close_all(self):
        self.close_calls += 1
        return {"closed": 2}


class FakeCameraOpenValidator:
    def __init__(self, result=None, error=None):
        self.result = result or {"ok": True, "issues": [], "cameras": []}
        self.error = error
        self.calls = []

    def validate(self, camera_ids):
        self.calls.append(list(camera_ids))
        if self.error:
            raise self.error
        return self.result


class FakeCameraCatalog:
    def __init__(self):
        self.sources = {
            1: DirectShowCameraSource(1, "GENERAL WEBCAM 1", "@device-a"),
            2: DirectShowCameraSource(2, "GENERAL WEBCAM 2", "@device-b"),
        }

    def refresh(self):
        return list(self.sources)

    def label(self, camera_id):
        return self.sources[camera_id].label

    def source(self, camera_id):
        return self.sources[camera_id]


class FakeStore:
    def __init__(self, root):
        self.root = Path(root)

    def arm_metadata(self, workcell, arm):
        return {"active_revision": "active"}

    def read_revision(self, workcell, arm, revision):
        if hasattr(self, "profile"):
            return self.profile
        return {"joint_limits": {f"J{index}": [-90, 90] for index in range(1, 7)},
                "safety_settings": {"minimum_speed": 1, "maximum_speed": 100,
                                    "raw_xy_envelope": {"minimum_x_mm": -100, "maximum_x_mm": 100,
                                                        "minimum_y_mm": -100, "maximum_y_mm": 100},
                                    "raw_z_envelope": {"minimum_z_mm": -100, "maximum_z_mm": 100},
                                    "travel_z_mm": 50},
                "height_layers": []}

    def revision_metadata(self, workcell, arm, revision):
        return {"status": "validated"}


class ReleaseTrackingHandle:
    def __init__(self):
        self.release_calls = 0
        self.close_calls = 0

    def release(self):
        self.release_calls += 1

    def close(self):
        self.close_calls += 1


class FakeArm:
    def __init__(self, states):
        self._states = list(states)
        self.commands = []
        self.joint_angle_calls = []
        self.pump_actions = []
        self.status = SimpleNamespace(
            state="Idle",
            cartesian=SimpleNamespace(x=198.67, y=0.0, z=230.72, a=0.0, b=0.0, c=0.0),
            angle=SimpleNamespace(a=11.0, b=22.0, c=33.0, x=44.0, y=5.0, z=66.0, d=0.0),
        )
        self.connected = True

    def send_msg(self, command, *, wait_ok, wait_idle=False):
        self.commands.append((command, wait_ok, wait_idle))

    def send_cmd_get_status(self, *, disable_debug):
        return self._states.pop(0) if self._states else None

    def _parse_status(self, raw):
        return (raw is not None, SimpleNamespace(state=raw) if raw is not None else None)

    def get_status(self, *, disable_debug):
        return self.status

    def set_joint_angle(self, angles, *, speed, is_relative, wait_ok):
        self.joint_angle_calls.append((angles, speed, is_relative, wait_ok))

    def pump_suction(self):
        self.pump_actions.append("suction_on")

    def pump_off(self):
        self.pump_actions.append("suction_off")

    def pump_blowing(self):
        self.pump_actions.append("blow")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class WlkataLikeParserArm:
    def __init__(self, raw_messages):
        self._raw_messages = list(raw_messages)
        self.parser_inputs = []

    def send_cmd_get_status(self, *, disable_debug):
        return self._raw_messages.pop(0) if self._raw_messages else None

    def _parse_status(self, raw):
        self.parser_inputs.append(raw)
        if raw.startswith("<Home,"):
            return (True, SimpleNamespace(state="Home"))
        if raw.startswith("<Idle,"):
            return (True, SimpleNamespace(state="Idle"))
        raise SystemExit(-1)


class InitializationServiceTests(unittest.TestCase):
    def test_connect_requires_explicit_acknowledgement_before_factory(self):
        calls = []
        service = InitializationService(lambda port: calls.append(port) or FakeArm(["Idle"]))

        with self.assertRaises(InitializationSafetyError):
            service.connect("COM5", confirmed=False)

        self.assertEqual([], calls)

    def test_connect_requires_a_fresh_parsed_status_before_reporting_connected(self):
        arm = FakeArm([None])
        released = []
        service = InitializationService(lambda _port: arm, release_arm=lambda: released.append(True))

        with self.assertRaises(RuntimeError):
            service.connect("COM5", confirmed=True)

        self.assertEqual([True], released)
        self.assertEqual({"port": None, "connected": False, "controller_state": None, "initialized": False}, service.status())

    def test_sdk_status_reader_extracts_complete_status_frame_from_mixed_serial_text(self):
        arm = WlkataLikeParserArm([
            "ok\r\nInfo,in homing moving...\r\n<Home,Angle(ABCDXYZ):0,0,0,0,0,0,0,Cartesian coordinate(XYZ RxRyRz):198.670,0,230.720,0,0,0,Pump PWM:0,Valve PWM:0,Motion_MODE:0>\r\n",
        ])

        state = InitializationService._read_sdk_status_once(arm)

        self.assertEqual("Home", state.state)
        self.assertEqual([
            "<Home,Angle(ABCDXYZ):0,0,0,0,0,0,0,Cartesian coordinate(XYZ RxRyRz):198.670,0,230.720,0,0,0,Pump PWM:0,Valve PWM:0,Motion_MODE:0>"
        ], arm.parser_inputs)

    def test_sdk_status_reader_ignores_startup_text_that_would_make_parser_exit(self):
        arm = WlkataLikeParserArm([
            "WLKATA Robot started successfully.Firmware version:20240820\r\n['$H'|'$X' to unlock]",
        ])

        self.assertIsNone(InitializationService._read_sdk_status_once(arm))
        self.assertEqual([], arm.parser_inputs)

    def test_home_timeout_sends_no_modes_after_unlock_and_home(self):
        clock = FakeClock()
        arm = FakeArm(["Idle", "Run"])
        service = InitializationService(lambda _port: arm, clock=clock, sleep=clock.sleep)

        with self.assertRaises(RuntimeError):
            service.initialize("COM5", confirmed=True, workspace_clear=True)

        self.assertEqual([("$X", False, False), ("$H", False, False)], arm.commands)
    def test_initialize_connects_then_runs_required_commands_in_order(self):
        arm = FakeArm(["Idle", "Idle", "Idle"])
        factory_ports = []
        service = InitializationService(lambda port: factory_ports.append(port) or arm)

        result = service.initialize("COM5", confirmed=True, workspace_clear=True)

        self.assertEqual(["COM5"], factory_ports)
        self.assertEqual(
            [("$X", False, False), ("$H", False, False), ("M20", False, False), ("G90", False, False)],
            arm.commands,
        )
        self.assertEqual(
            {"port": "COM5", "connected": True, "controller_state": "Idle", "initialized": True},
            result,
        )

    def test_initialize_requires_workspace_confirmation_before_connecting(self):
        factory_calls = []
        service = InitializationService(lambda port: factory_calls.append(port))

        with self.assertRaises(InitializationSafetyError):
            service.initialize("COM5", confirmed=True, workspace_clear=False)

        self.assertEqual([], factory_calls)
        self.assertEqual(False, service.status()["initialized"])

    def test_initialize_stops_after_home_when_post_home_state_is_not_idle(self):
        clock = FakeClock()
        arm = FakeArm(["Idle", "Alarm"])
        service = InitializationService(lambda port: arm, clock=clock, sleep=clock.sleep)

        with self.assertRaises(RuntimeError):
            service.initialize("COM5", confirmed=True, workspace_clear=True)

        self.assertEqual([("$X", False, False), ("$H", False, False)], arm.commands)

    def test_initialize_rejects_unparseable_post_home_state_without_sending_modes(self):
        clock = FakeClock()
        arm = FakeArm(["Idle", "Idle-ish"])
        service = InitializationService(lambda port: arm, clock=clock, sleep=clock.sleep)

        with self.assertRaises(RuntimeError):
            service.initialize("COM5", confirmed=True, workspace_clear=True)

        self.assertEqual([("$X", False, False), ("$H", False, False)], arm.commands)

    def test_initialize_rejects_blank_or_non_string_port_before_connecting(self):
        factory_calls = []
        service = InitializationService(lambda port: factory_calls.append(port))

        for port in ("", "   ", None, 5):
            with self.assertRaises(ValueError):
                service.initialize(port, confirmed=True, workspace_clear=True)

        self.assertEqual([], factory_calls)

    def test_home_again_does_not_send_modes_when_post_home_state_is_not_idle(self):
        clock = FakeClock()
        arm = FakeArm(["Alarm"])
        service = InitializationService(lambda port: arm, clock=clock, sleep=clock.sleep)
        service._arm = arm
        service._port = "COM5"

        with self.assertRaises(RuntimeError):
            service.home_again(confirmed=True, workspace_clear=True)

        self.assertEqual([("$H", False, False)], arm.commands)

    def test_unlock_only_sends_unlock_and_does_not_mark_initialized(self):
        arm = FakeArm(["Idle"])
        service = InitializationService(lambda port: arm)
        service._arm = arm
        service._port = "COM5"

        result = service.unlock_only(confirmed=True)

        self.assertEqual([("$X", False, False)], arm.commands)
        self.assertFalse(result["initialized"])
        self.assertEqual("Idle", result["controller_state"])

    def test_missing_controller_state_is_not_initialized(self):
        clock = FakeClock()
        arm = FakeArm([None])
        service = InitializationService(lambda port: arm, clock=clock, sleep=clock.sleep)

        with self.assertRaises(RuntimeError):
            service.initialize("COM5", confirmed=True, workspace_clear=True)

        self.assertEqual([], arm.commands)


@unittest.skipUnless(create_app is not None, "FastAPI is not installed in this Python environment")
class InitializationApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        self.temporary_directory = TemporaryDirectory()
        self.arm = FakeArm(["Idle", "Idle", "Idle"])
        self.hardware = FakeHardware(self.arm)
        self.motion = FakeMotion()
        self.store = FakeStore(self.temporary_directory.name)
        self.client = TestClient(create_app(store=self.store, hardware=self.hardware, motion=self.motion))

    def tearDown(self):
        self.client.close()
        self.temporary_directory.cleanup()

    @contextmanager
    def _motion_lock_held(self, motion):
        acquired, release = Event(), Event()
        failures = []

        def hold_lock():
            try:
                with motion.rescan_guard():
                    acquired.set()
                    release.wait(timeout=5)
            except Exception as error:
                failures.append(error)

        thread = Thread(target=hold_lock)
        thread.start()
        self.assertTrue(acquired.wait(timeout=1), "test thread did not acquire the shared motion lock")
        try:
            yield
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "test thread did not release the shared motion lock")
        self.assertEqual([], failures)

    def test_connect_and_status_use_the_hardware_owned_arm(self):
        response = self.client.post("/api/hardware/connect", json={"port": "COM5", "confirmed": True})

        self.assertEqual(200, response.status_code)
        self.assertEqual([], self.arm.commands)
        self.assertEqual(["COM5"], self.hardware.connected_ports)
        self.assertEqual(
            {"port": "COM5", "connected": True, "controller_state": "Idle", "initialized": False},
            self.client.get("/api/status").json()["initialization"],
        )

    def test_camera_snapshot_returns_one_jpeg_without_streaming_forever(self):
        self.hardware.camera_candidates = [2]
        self.client.post("/api/hardware/rescan", json={})
        response = self.client.get("/api/cameras/2/snapshot")

        self.assertEqual(200, response.status_code)
        self.assertEqual("image/jpeg", response.headers["content-type"])
        self.assertGreater(len(response.content), 0)

    def test_camera_calibration_accepts_explicit_world_coordinates_per_marker(self):
        from fastapi.testclient import TestClient
        from robot_control_web.profile_store import ProfileStore

        store = ProfileStore(self.temporary_directory.name)
        store.create_revision("workcell-a", "right-arm", {"camera_calibrations": {}}, "base")
        hardware = FakeHardware(self.arm)
        hardware.camera_candidates = [4]
        client = TestClient(create_app(
            store=store,
            hardware=hardware,
            motion=self.motion,
            frame_encoder=lambda _frame: b"jpeg",
        ))
        try:
            client.post("/api/hardware/rescan", json={})
            frozen = client.post("/api/cameras/4/freeze-frame", json={}).json()

            response = client.post("/api/cameras/4/calibrations", json={
                "workstation_id": "workcell-a",
                "arm_id": "right-arm",
                "revision": "base",
                "new_revision": "camera-4-custom-grid",
                "frame_token": frozen["frame_token"],
                "confirmed": True,
                "observations": {
                    "p11": {"pixel": [0, 0], "world": [650, 70]},
                    "p21": {"pixel": [100, 0], "world": [800, 70]},
                    "p12": {"pixel": [0, 100], "world": [650, 100]},
                    "p22": {"pixel": [100, 100], "world": [800, 100]},
                },
            })
        finally:
            client.close()

        self.assertEqual(201, response.status_code, response.text)
        body = response.json()
        self.assertLess(body["fit_error_mm"]["max"], 0.01)
        profile = store.read_revision("workcell-a", "right-arm", "camera-4-custom-grid")
        calibration = profile["camera_calibrations"]["4"]
        self.assertEqual([650.0, 70.0], calibration["observations"]["p11"]["world_mm"])
        self.assertEqual([0.0, 0.0], calibration["observations"]["p11"]["pixel"])

    def test_camera_calibration_import_json_endpoint_is_not_public_flow(self):
        from fastapi.testclient import TestClient
        from robot_control_web.profile_store import ProfileStore

        store = ProfileStore(self.temporary_directory.name)
        store.create_revision("workcell-a", "right-arm", {"camera_calibrations": {}}, "base")
        client = TestClient(create_app(store=store, hardware=self.hardware, motion=self.motion))
        try:
            response = client.post("/api/cameras/4/calibrations/import-json", json={})
        finally:
            client.close()

        self.assertEqual(404, response.status_code, response.text)

    def test_camera_calibration_rejects_legacy_pixel_only_observations(self):
        from fastapi.testclient import TestClient
        from robot_control_web.profile_store import ProfileStore

        store = ProfileStore(self.temporary_directory.name)
        store.create_revision("workcell-a", "right-arm", {"camera_calibrations": {}}, "base")
        hardware = FakeHardware(self.arm)
        hardware.camera_candidates = [4]
        client = TestClient(create_app(
            store=store,
            hardware=hardware,
            motion=self.motion,
            frame_encoder=lambda _frame: b"jpeg",
        ))
        try:
            client.post("/api/hardware/rescan", json={})
            frozen = client.post("/api/cameras/4/freeze-frame", json={}).json()
            response = client.post("/api/cameras/4/calibrations", json={
                "workstation_id": "workcell-a",
                "arm_id": "right-arm",
                "revision": "base",
                "frame_token": frozen["frame_token"],
                "confirmed": True,
                "observations": {
                    "p11": [0, 0],
                    "p21": [100, 0],
                    "p12": [0, 100],
                    "p22": [100, 100],
                },
            })
        finally:
            client.close()

        self.assertEqual(422, response.status_code, response.text)
        self.assertIn("pixel and world coordinates", response.text)

    def test_status_exposes_discovered_camera_list_for_page_reload(self):
        self.hardware.camera_candidates = [1, 3]
        self.client.post("/api/hardware/rescan", json={})

        response = self.client.get("/api/status")

        self.assertEqual(200, response.status_code)
        cameras = response.json()["cameras"]
        self.assertEqual([1, 3], [camera["index"] for camera in cameras])
        self.assertTrue(all(isinstance(camera["label"], str) and camera["label"] for camera in cameras))

    def test_rescan_exposes_camera_identity_and_profile_display_name(self):
        from fastapi.testclient import TestClient

        catalog = FakeCameraCatalog()
        device_id = camera_device_id("@device-a")
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_catalog=catalog, project_root=Path(self.temporary_directory.name),
        ))
        try:
            rename = client.post("/api/camera-profile/name", json={"device_id": device_id, "display_name": "右側抓取鏡頭"})
            self.hardware.camera_candidates = [1, 2]
            response = client.post("/api/hardware/rescan", json={})
        finally:
            client.close()

        self.assertEqual(200, rename.status_code)
        cameras = response.json()["cameras"]
        self.assertEqual("右側抓取鏡頭", cameras[0]["label"])
        self.assertEqual("右側抓取鏡頭", cameras[0]["display_name"])
        self.assertEqual("GENERAL WEBCAM 1", cameras[0]["raw_label"])
        self.assertEqual(device_id, cameras[0]["device_id"])
        self.assertEqual("@device-a", cameras[0]["device_path"])

    def test_open_camera_windows_uses_profile_display_names(self):
        manager = FakeCameraWindowManager()
        catalog = FakeCameraCatalog()
        from fastapi.testclient import TestClient

        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager, camera_catalog=catalog,
            project_root=Path(self.temporary_directory.name),
        ))
        try:
            self.hardware.camera_candidates = [1, 2]
            client.post("/api/camera-profile/name", json={"device_id": camera_device_id("@device-a"), "display_name": "右側抓取鏡頭"})
            client.post("/api/hardware/rescan", json={})
            response = client.post("/api/camera-windows/open", json={"camera_ids": [1]})
        finally:
            client.close()

        self.assertEqual(201, response.status_code)
        self.assertEqual({1: "右側抓取鏡頭"}, manager.open_calls[0][2])

    def test_status_exposes_serial_ports_for_page_reload(self):
        self.hardware.ports = [{"device": "COM5", "description": "USB Serial", "hwid": "USB VID:PID"}]

        response = self.client.get("/api/status")

        self.assertEqual(200, response.status_code)
        self.assertEqual(
            [{"device": "COM5", "description": "USB Serial", "hwid": "USB VID:PID"}],
            response.json()["ports"],
        )

    def test_open_camera_windows_requires_discovered_cameras(self):
        manager = FakeCameraWindowManager()
        from fastapi.testclient import TestClient

        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager,
        ))
        try:
            response = client.post("/api/camera-windows/open", json={"camera_ids": [1]})
        finally:
            client.close()

        self.assertEqual(422, response.status_code)
        self.assertEqual([], manager.open_calls)

    def test_open_camera_windows_launches_selected_discovered_cameras(self):
        manager = FakeCameraWindowManager()
        from fastapi.testclient import TestClient

        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager,
            camera_catalog=FakeCameraCatalog(),
            project_root=Path("C:/example/project"),
        ))
        try:
            self.hardware.camera_candidates = [1, 2]
            client.post("/api/hardware/rescan", json={})
            response = client.post("/api/camera-windows/open", json={"camera_ids": [1]})
        finally:
            client.close()

        self.assertEqual(201, response.status_code)
        body = response.json()
        self.assertEqual(1, body["windows"][0]["camera_id"])
        self.assertEqual("opening", body["windows"][0]["status"])
        self.assertTrue(body["windows"][0]["label"])
        self.assertEqual([1], manager.open_calls[0][0])
        self.assertEqual(Path("C:/example/project"), manager.open_calls[0][1])
        self.assertEqual({1: body["windows"][0]["label"]}, manager.open_calls[0][2])

    def test_open_camera_windows_validates_selected_cameras_before_launch(self):
        manager = FakeCameraWindowManager()
        validator = FakeCameraOpenValidator(result={
            "ok": True,
            "issues": [],
            "warnings": [{"code": "black_frame", "camera_id": 1}],
            "cameras": [{"camera_id": 1}, {"camera_id": 2}],
        })
        from fastapi.testclient import TestClient

        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager,
            camera_open_validator=validator,
            camera_catalog=FakeCameraCatalog(),
        ))
        try:
            self.hardware.camera_candidates = [1, 2]
            client.post("/api/hardware/rescan", json={})
            response = client.post("/api/camera-windows/open", json={"camera_ids": [1, 2]})
        finally:
            client.close()

        self.assertEqual(201, response.status_code)
        self.assertEqual("black_frame", response.json()["validation"]["warnings"][0]["code"])
        self.assertEqual([[1, 2]], validator.calls)
        self.assertEqual([1, 2], manager.open_calls[0][0])

    def test_open_camera_windows_does_not_launch_when_validation_fails(self):
        from robot_control_web.camera_open_validator import CameraValidationError
        from fastapi.testclient import TestClient

        manager = FakeCameraWindowManager()
        validator = FakeCameraOpenValidator(error=CameraValidationError({
            "ok": False,
            "issues": [{"code": "duplicate_frame", "camera_ids": [1, 2]}],
            "cameras": [],
        }))
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager,
            camera_open_validator=validator,
        ))
        try:
            self.hardware.camera_candidates = [1, 2]
            client.post("/api/hardware/rescan", json={})
            response = client.post("/api/camera-windows/open", json={"camera_ids": [1, 2]})
        finally:
            client.close()

        self.assertEqual(409, response.status_code)
        self.assertEqual("camera_validation_failed", response.json()["detail"])
        self.assertEqual("duplicate_frame", response.json()["validation"]["issues"][0]["code"])
        self.assertEqual([], manager.open_calls)

    def test_close_camera_windows_closes_all_native_windows(self):
        manager = FakeCameraWindowManager()
        from fastapi.testclient import TestClient

        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion,
            camera_window_manager=manager,
        ))
        try:
            response = client.post("/api/camera-windows/close", json={})
        finally:
            client.close()

        self.assertEqual(200, response.status_code)
        self.assertEqual({"closed": 2}, response.json())
        self.assertEqual(1, manager.close_calls)

    def test_live_camera_stream_uses_low_latency_preview_interval(self):
        from robot_control_web.app import CAMERA_STREAM_INTERVAL_SECONDS

        self.assertLessEqual(CAMERA_STREAM_INTERVAL_SECONDS, 0.05)
        self.assertGreaterEqual(CAMERA_STREAM_INTERVAL_SECONDS, 0.03)

    def test_connect_requires_confirmed_true_before_opening_the_port(self):
        response = self.client.post("/api/hardware/connect", json={"port": "COM5"})

        self.assertEqual(423, response.status_code)
        self.assertEqual([], self.hardware.connected_ports)

    def test_unparsed_connect_status_is_rejected_before_status_reports_an_arm(self):
        arm = FakeArm([None])
        hardware = FakeHardware(arm)
        clock = FakeClock()
        initialization = InitializationService(
            hardware.connect_arm, release_arm=hardware.close, clock=clock, sleep=clock.sleep,
        )
        client = self.client.__class__(create_app(
            store=FakeStore(self.temporary_directory.name), hardware=hardware, motion=FakeMotion(),
            initialization=initialization,
        ))
        try:
            response = client.post("/api/hardware/connect", json={"port": "COM5", "confirmed": True})
            status = client.get("/api/status").json()
        finally:
            client.close()

        self.assertEqual(409, response.status_code)
        self.assertFalse(status["arm_connected"])
        self.assertEqual({"port": None, "connected": False, "controller_state": None, "initialized": False}, status["initialization"])

    def test_initialization_confirmation_is_required_before_hardware_commands(self):
        response = self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True})

        self.assertEqual(423, response.status_code)
        self.assertEqual([], self.hardware.connected_ports)
        self.assertEqual([], self.arm.commands)

    def test_unlock_and_home_confirmation_are_required_before_hardware_commands(self):
        self.client.post("/api/hardware/connect", json={"port": "COM5", "confirmed": True})

        self.assertEqual(423, self.client.post("/api/hardware/unlock", json={}).status_code)
        self.assertEqual(423, self.client.post("/api/hardware/home", json={"confirmed": True}).status_code)
        self.assertEqual([], self.arm.commands)

    def test_rescan_clears_initialization_state_after_hardware_release(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        self.assertTrue(self.client.get("/api/status").json()["initialization"]["initialized"])
        self.assertEqual(200, self.client.post("/api/hardware/rescan", json={}).status_code)
        self.assertEqual(
            {"port": None, "connected": False, "controller_state": None, "initialized": False},
            self.client.get("/api/status").json()["initialization"],
        )

    def test_execute_endpoints_are_blocked_before_dispatch_until_initialized(self):
        payload = {"workstation_id": "cell", "arm_id": "right", "revision": "active", "confirmed": True}

        for endpoint, body in (
            ("/api/motion/joint-execute", {**payload, "pose": {f"J{index}": 0 for index in range(1, 7)}, "speed": 10}),
            ("/api/motion/world-approach-execute", {**payload, "world_x_mm": 0, "world_y_mm": 0, "raw_z_mm": 0, "speed": 10}),
            ("/api/motion/raw-robot/execute", {**payload, "raw_x_mm": 0, "raw_y_mm": 0, "raw_z_mm": 0, "speed": 10}),
        ):
            response = self.client.post(endpoint, json=body)
            self.assertEqual(423, response.status_code, endpoint)
        self.assertEqual([], self.motion.dispatches)

    def test_initialized_world_execute_requires_calibration_evidence_before_dispatch(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        response = self.client.post("/api/motion/world-approach-execute", json={
            "workstation_id": "cell", "arm_id": "right", "revision": "active", "confirmed": True,
            "world_x_mm": 0, "world_y_mm": 0, "raw_z_mm": 0, "speed": 10,
        })

        self.assertEqual(423, response.status_code)
        self.assertEqual([], self.motion.dispatches)

    def test_world_preview_requires_the_same_calibration_evidence_as_execute(self):
        response = self.client.post("/api/motion/world-approach-preview", json={
            "workstation_id": "cell", "arm_id": "right", "revision": "active",
            "world_x_mm": 0, "world_y_mm": 0, "raw_z_mm": 0, "speed": 10,
        })

        self.assertEqual(423, response.status_code)

    def test_world_execute_fails_closed_when_any_height_layer_is_malformed(self):
        profile = self.store.read_revision("cell", "right", "active")
        profile.update({
            "axis_mapping": {"X": ["X", 1], "Y": ["Y", 1], "Z": ["Z", 1]},
            "world_to_robot": {"formula": {
                "robot_x_mm": {"world_x_coefficient": 1, "world_y_coefficient": 0, "constant": 0},
                "robot_y_mm": {"world_x_coefficient": 0, "world_y_coefficient": 1, "constant": 0},
            }},
            "height_layers": [None, {"raw_z_mm": 0, "approach_z_mm": 10, "measured": True, "validated": True,
                                       "world_to_robot": {"formula": {
                                           "robot_x_mm": {"world_x_coefficient": 1, "world_y_coefficient": 0, "constant": 0},
                                           "robot_y_mm": {"world_x_coefficient": 0, "world_y_coefficient": 1, "constant": 0},
                                       }}}],
        })
        self.store.profile = profile
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        response = self.client.post("/api/motion/world-approach-execute", json={
            "workstation_id": "cell", "arm_id": "right", "revision": "active", "confirmed": True,
            "world_x_mm": 0, "world_y_mm": 0, "raw_z_mm": 0, "speed": 10,
        })

        self.assertEqual(423, response.status_code)
        self.assertEqual([], self.motion.dispatches)

    def test_initialized_raw_and_joint_execute_do_not_require_world_calibration_evidence(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        base = {"workstation_id": "cell", "arm_id": "right", "revision": "active", "confirmed": True, "speed": 10}

        joint = self.client.post("/api/motion/joint-execute", json={**base, "pose": {f"J{index}": 0 for index in range(1, 7)}})
        raw = self.client.post("/api/motion/raw-robot/execute", json={**base, "raw_x_mm": 0, "raw_y_mm": 0, "raw_z_mm": 0})

        self.assertEqual(200, joint.status_code)
        self.assertEqual(200, raw.status_code)
        self.assertEqual(["joint", "raw"], [event[0] for event in self.motion.dispatches])

    def test_temporary_right_arm_cartesian_jog_requires_initialized_controller(self):
        response = self.client.post("/api/right-arm/cartesian-jog", json={
            "axis": "X", "increment_mm": 5, "speed": 20, "confirmed": True,
        })

        self.assertEqual(423, response.status_code)
        self.assertEqual([], self.arm.commands)

    def test_temporary_right_arm_cartesian_jog_sends_small_relative_move_after_initialization(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        response = self.client.post("/api/right-arm/cartesian-jog", json={
            "axis": "X", "increment_mm": 5, "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code)
        self.assertIn(("M20 G91 G1 X5 F1200", True, True), self.arm.commands)

    def test_temporary_right_arm_cartesian_jog_rejects_large_or_unconfirmed_moves(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        large = self.client.post("/api/right-arm/cartesian-jog", json={
            "axis": "X", "increment_mm": 25, "speed": 20, "confirmed": True,
        })
        unconfirmed = self.client.post("/api/right-arm/cartesian-jog", json={
            "axis": "X", "increment_mm": 5, "speed": 20,
        })

        self.assertEqual(422, large.status_code)
        self.assertEqual(423, unconfirmed.status_code)

    def test_temporary_right_arm_absolute_cartesian_uses_bounded_direct_command(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        response = self.client.post("/api/right-arm/cartesian-target", json={
            "x": 198.67, "y": 0, "z": 230.72, "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code)
        self.assertIn(("M20 G90 G1 X198.67 Y0.00 Z230.72 F1200", True, True), self.arm.commands)

    def test_temporary_right_arm_joint_jog_sends_one_relative_axis_after_initialization(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        response = self.client.post("/api/right-arm/joint-jog", json={
            "joint": "J2", "increment_deg": -5, "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code)
        self.assertIn(("M21 G91 Y-5 F1200", True, True), self.arm.commands)
        self.assertEqual("M21 G91 Y-5 F1200", response.json()["command"])
        self.assertEqual([], self.arm.joint_angle_calls)

    def test_temporary_right_arm_joint_jog_rejects_an_absolute_target_past_the_joint_limit(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        self.arm.status.angle = SimpleNamespace(a=0.0, b=0.0, c=59.0, x=0.0, y=0.0, z=0.0, d=0.0)
        commands_before_jog = list(self.arm.commands)

        response = self.client.post("/api/right-arm/joint-jog", json={
            "joint": "J3", "increment_deg": 5, "speed": 20, "confirmed": True,
        })

        self.assertEqual(422, response.status_code, response.text)
        self.assertIn("J3", response.json()["detail"])
        self.assertEqual(commands_before_jog, self.arm.commands)

    def test_temporary_right_arm_joint_jog_only_validates_the_axis_being_adjusted(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        self.arm.status.angle = SimpleNamespace(
            a=0.0, b=-46.272, c=-3.273, x=0.0, y=37.845, z=8.422, d=0.0,
        )

        response = self.client.post("/api/right-arm/joint-jog", json={
            "joint": "J1", "increment_deg": 5, "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code, response.text)
        self.assertIn(("M21 G91 X5 F1200", True, True), self.arm.commands)

    def test_temporary_right_arm_joint_pose_reads_current_angles_without_motion(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_read = list(self.arm.commands)

        response = self.client.get("/api/right-arm/joint-pose")

        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual({"J1": 11.0, "J2": 22.0, "J3": 33.0, "J4": 44.0, "J5": 5.0, "J6": 66.0}, response.json()["joints"])
        self.assertEqual(commands_before_read, self.arm.commands)
        self.assertEqual([], self.arm.joint_angle_calls)

    def test_temporary_right_arm_joint_target_sends_complete_absolute_pose_after_initialization(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        pose = {f"J{index}": 0 for index in range(1, 7)}

        response = self.client.post("/api/right-arm/joint-target", json={
            "pose": pose, "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code)
        self.assertEqual([({1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0, 6: 0.0}, 1200.0, False, True)], self.arm.joint_angle_calls)

    def test_temporary_right_arm_suction_requires_initialized_controller_and_confirmation(self):
        uninitialized = self.client.post("/api/right-arm/suction", json={
            "action": "suction_on", "confirmed": True,
        })

        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        unconfirmed = self.client.post("/api/right-arm/suction", json={"action": "suction_on"})

        self.assertEqual(423, uninitialized.status_code)
        self.assertEqual(423, unconfirmed.status_code)
        self.assertEqual([], self.arm.pump_actions)

    def test_temporary_right_arm_suction_endpoint_controls_only_the_end_effector(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_suction = list(self.arm.commands)

        suction_on = self.client.post("/api/right-arm/suction", json={"action": "suction_on", "confirmed": True})
        suction_off = self.client.post("/api/right-arm/suction", json={"action": "suction_off", "confirmed": True})
        blow = self.client.post("/api/right-arm/suction", json={"action": "blow", "confirmed": True})

        self.assertEqual(200, suction_on.status_code)
        self.assertEqual(200, suction_off.status_code)
        self.assertEqual(200, blow.status_code)
        self.assertEqual(["suction_on", "suction_off", "blow"], self.arm.pump_actions)
        self.assertEqual(commands_before_suction, self.arm.commands)
        self.assertEqual([], self.arm.joint_angle_calls)
        self.assertEqual(False, blow.json()["arm_motion_sent"])

    def test_temporary_right_arm_box_pose_records_grid_id_and_joint_pose_then_executes_saved_pose(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        client = self.client.__class__(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_box_pose = list(self.arm.commands)

        current = client.get("/api/right-arm/box-pose")
        recorded = client.post("/api/right-arm/box-poses", json={
            "grid_id": "L1-A1", "record_confirmed": True,
        })
        executed = client.post("/api/right-arm/box-poses/L1-A1/execute", json={
            "speed": 35, "confirmed": True,
        })

        self.assertEqual(200, current.status_code, current.text)
        self.assertEqual({"J1": 11.0, "J2": 22.0, "J3": 33.0, "J4": 44.0, "J5": 5.0, "J6": 66.0}, current.json()["joints"])
        self.assertEqual(201, recorded.status_code, recorded.text)
        self.assertEqual(200, executed.status_code, executed.text)
        self.assertEqual([({1: 11.0, 2: 22.0, 3: 33.0, 4: 44.0, 5: 5.0, 6: 66.0}, 2100.0, False, True)], self.arm.joint_angle_calls)
        self.assertEqual("L1-A1", executed.json()["grid_id"])
        self.assertEqual(commands_before_box_pose, self.arm.commands)
        self.assertTrue((Path(project.name) / "right_arm_web_box_poses.json").exists())

    def test_temporary_right_arm_box_pose_rejects_saving_an_out_of_range_joint_pose(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        self.arm.status.angle = SimpleNamespace(a=0.0, b=0.0, c=77.112, x=0.0, y=0.0, z=0.0, d=0.0)
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        response = client.post("/api/right-arm/box-poses", json={
            "grid_id": "L1-A1", "record_confirmed": True,
        })

        self.assertEqual(422, response.status_code, response.text)
        self.assertIn("J3", response.json()["detail"])
        self.assertFalse((Path(project.name) / "right_arm_web_box_poses.json").exists())

    def test_box_pose_read_allows_custom_end_orientation_while_teaching_stays_vertical_only(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        self.arm.status.cartesian = SimpleNamespace(
            x=51.997, y=-169.867, z=58.341, a=0.0, b=0.0, c=-172.978,
        )
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})

        box_pose = client.get("/api/right-arm/box-pose")
        teaching_pose = client.get("/api/right-arm/teaching-pose")

        self.assertEqual(200, box_pose.status_code, box_pose.text)
        self.assertEqual(-172.978, box_pose.json()["cartesian"]["c"])
        self.assertEqual(423, teaching_pose.status_code, teaching_pose.text)

    def test_vertical_workspace_records_a_tool_down_reference_and_safe_sample_without_motion(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_recording = list(self.arm.commands)

        reference = client.post("/api/right-arm/vertical-workspace/reference", json={"record_confirmed": True})
        sample = client.post("/api/right-arm/vertical-workspace/samples", json={
            "sample_id": "CLEAR-01", "layer_id": "CLEARANCE", "record_confirmed": True,
        })
        workspace = client.get("/api/right-arm/vertical-workspace")

        self.assertEqual(201, reference.status_code, reference.text)
        self.assertEqual(201, sample.status_code, sample.text)
        self.assertEqual(200, workspace.status_code, workspace.text)
        self.assertEqual({"a": 0.0, "b": 0.0, "c": 0.0}, workspace.json()["reference"]["cartesian_orientation"])
        self.assertEqual("CLEAR-01", workspace.json()["samples"][0]["sample_id"])
        self.assertEqual("CLEARANCE", workspace.json()["samples"][0]["layer_id"])
        self.assertEqual(commands_before_recording, self.arm.commands)
        self.assertTrue((Path(project.name) / "right_arm_web_vertical_workspace.json").exists())

    def test_vertical_workspace_executes_only_a_recorded_tool_down_sample_with_explicit_orientation(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        self.assertEqual(201, client.post(
            "/api/right-arm/vertical-workspace/reference", json={"record_confirmed": True},
        ).status_code)
        self.assertEqual(201, client.post("/api/right-arm/vertical-workspace/samples", json={
            "sample_id": "PICK-01", "layer_id": "CONVEYOR", "record_confirmed": True,
        }).status_code)

        response = client.post("/api/right-arm/vertical-workspace/samples/PICK-01/execute", json={
            "speed": 20, "confirmed": True,
        })

        self.assertEqual(200, response.status_code, response.text)
        self.assertIn(("M20 G90 G1 X198.67 Y0.00 Z230.72 A0.00 B0.00 C0.00 F1200", True, True), self.arm.commands)
        self.assertTrue(response.json()["tool_down_locked"])

    def test_vertical_workspace_replacing_the_reference_requires_explicitly_clearing_old_samples(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        client = TestClient(create_app(
            store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name),
        ))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        client.post("/api/right-arm/vertical-workspace/reference", json={"record_confirmed": True})
        client.post("/api/right-arm/vertical-workspace/samples", json={
            "sample_id": "CLEAR-01", "layer_id": "CLEARANCE", "record_confirmed": True,
        })
        self.arm.status.cartesian = SimpleNamespace(x=198.67, y=0.0, z=230.72, a=0.2, b=0.0, c=0.0)

        rejected = client.post("/api/right-arm/vertical-workspace/reference", json={"record_confirmed": True})
        replaced = client.post("/api/right-arm/vertical-workspace/reference", json={
            "record_confirmed": True, "reset_samples": True,
        })
        workspace = client.get("/api/right-arm/vertical-workspace")

        self.assertEqual(409, rejected.status_code, rejected.text)
        self.assertEqual(201, replaced.status_code, replaced.text)
        self.assertTrue(replaced.json()["samples_reset"])
        self.assertEqual([], workspace.json()["samples"])

    def test_existing_right_arm_world_model_is_loaded_from_project_root(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        model_path = Path(project.name) / "right_arm_world_to_robot_affine.json"
        model_path.write_text("""{
          "model_type": "affine_world_xy_to_right_robot_cartesian_xy",
          "formula": {
            "robot_x_mm": {"world_x_coefficient": -0.02, "world_y_coefficient": 0.65, "constant": 163.5},
            "robot_y_mm": {"world_x_coefficient": -0.99, "world_y_coefficient": 0.01, "constant": 915.1}
          },
          "selected_point_ids": ["V1", "V2", "V3"],
          "mean_residual_mm": 0.69,
          "max_residual_mm": 1.22
        }""", encoding="utf-8")
        from fastapi.testclient import TestClient
        client = TestClient(create_app(store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name)))
        self.addCleanup(client.close)

        response = client.get("/api/right-arm/existing-world-model")

        self.assertEqual(200, response.status_code)
        body = response.json()
        self.assertEqual("right_arm_world_to_robot_affine.json", body["source_file"])
        self.assertEqual(-0.02, body["model"]["a11"])
        self.assertEqual(0.65, body["model"]["a12"])
        self.assertEqual(163.5, body["model"]["tx"])
        self.assertEqual(-0.99, body["model"]["a21"])
        self.assertEqual(0.01, body["model"]["a22"])
        self.assertEqual(915.1, body["model"]["ty"])

    def test_temporary_teaching_pose_read_is_idle_only_and_never_sends_motion(self):
        self.client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_read = list(self.arm.commands)

        response = self.client.get("/api/right-arm/teaching-pose")

        self.assertEqual(200, response.status_code)
        self.assertEqual({"x": 198.67, "y": 0.0, "z": 230.72, "a": 0.0, "b": 0.0, "c": 0.0}, response.json()["cartesian"])
        self.assertEqual(commands_before_read, self.arm.commands)
        self.assertEqual([], self.arm.joint_angle_calls)

    def test_temporary_teaching_record_requires_explicit_overwrite_and_preserves_source_files(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        source = Path(project.name) / "right_arm_teaching_points.json"
        source.write_text('{"points":[{"id":"SOURCE"}]}', encoding="utf-8")
        from fastapi.testclient import TestClient
        client = TestClient(create_app(store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name)))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_record = list(self.arm.commands)
        payload = {"point_id": "R1", "world_x_mm": 800, "world_y_mm": 70, "target_z_mm": 230.72,
                   "record_confirmed": True}

        first = client.post("/api/right-arm/teaching-points", json=payload)
        duplicate = client.post("/api/right-arm/teaching-points", json=payload)
        replaced = client.post("/api/right-arm/teaching-points", json={**payload, "overwrite": True})

        self.assertEqual(201, first.status_code)
        self.assertEqual(409, duplicate.status_code)
        self.assertEqual(201, replaced.status_code)
        self.assertTrue((Path(project.name) / "right_arm_web_teaching_points.json").exists())
        self.assertEqual('{"points":[{"id":"SOURCE"}]}', source.read_text(encoding="utf-8"))
        self.assertEqual(commands_before_record, self.arm.commands)

    def test_temporary_teaching_delete_selected_point_invalidates_saved_model_without_motion(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        source = Path(project.name) / "right_arm_teaching_points.json"
        source.write_text('{"points":[{"id":"SOURCE"}]}', encoding="utf-8")
        web_points = Path(project.name) / "right_arm_web_teaching_points.json"
        web_points.write_text(json.dumps({
            "points": [
                {
                    "id": "P32", "world_x_mm": 900, "world_y_mm": 100, "target_z_mm": 55.93,
                    "cartesian": {"x": 206.67, "y": 12.97, "z": 55.93, "a": 0, "b": 0, "c": 0},
                },
                {
                    "id": "P52", "world_x_mm": 1100, "world_y_mm": 100, "target_z_mm": 55.93,
                    "cartesian": {"x": 208.67, "y": -180.0, "z": 55.93, "a": 0, "b": 0, "c": 0},
                },
            ],
        }), encoding="utf-8")
        model = Path(project.name) / "right_arm_web_world_to_robot_affine.json"
        model.write_text('{"point_count":2}', encoding="utf-8")
        from fastapi.testclient import TestClient
        client = TestClient(create_app(store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name)))
        self.addCleanup(client.close)
        commands_before_delete = list(self.arm.commands)

        response = client.delete("/api/right-arm/teaching-points/P32")

        self.assertEqual(200, response.status_code, response.text)
        body = response.json()
        self.assertTrue(body["deleted"])
        self.assertEqual("P32", body["point_id"])
        self.assertTrue(body["model_invalidated"])
        self.assertEqual(["P52"], [point["id"] for point in body["points"]])
        self.assertEqual(["P52"], [point["id"] for point in json.loads(web_points.read_text(encoding="utf-8"))["points"]])
        self.assertFalse(model.exists())
        self.assertEqual('{"points":[{"id":"SOURCE"}]}', source.read_text(encoding="utf-8"))
        self.assertEqual(commands_before_delete, self.arm.commands)

    def test_temporary_teaching_fit_saves_web_model_with_excluded_validation(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        from fastapi.testclient import TestClient
        client = TestClient(create_app(store=self.store, hardware=self.hardware, motion=self.motion, project_root=Path(project.name)))
        self.addCleanup(client.close)
        client.post("/api/hardware/initialize", json={"port": "COM5", "confirmed": True, "workspace_clear": True})
        commands_before_fit = list(self.arm.commands)
        samples = [("R1", 800, 70), ("R2", 1000, 70), ("R3", 800, 140), ("R4", 1000, 140), ("R5", 900, 105)]
        for point_id, world_x, world_y in samples:
            self.arm.status.cartesian = SimpleNamespace(
                x=0.5 * world_x + 0.2 * world_y + 10,
                y=-0.3 * world_x + 0.4 * world_y + 20,
                z=230.72, a=0.0, b=0.0, c=0.0,
            )
            record = client.post("/api/right-arm/teaching-points", json={
                "point_id": point_id, "world_x_mm": world_x, "world_y_mm": world_y,
                "target_z_mm": 230.72, "record_confirmed": True,
            })
            self.assertEqual(201, record.status_code)

        response = client.post("/api/right-arm/teaching-model", json={
            "teaching_point_ids": ["R1", "R2", "R3", "R4"], "validation_point_id": "R5", "target_z_mm": 230.72,
        })

        self.assertEqual(201, response.status_code)
        body = response.json()
        self.assertEqual(["R1", "R2", "R3", "R4"], body["model"]["selected_point_ids"])
        self.assertAlmostEqual(0.5, body["model"]["a11"], places=6)
        self.assertAlmostEqual(0.2, body["model"]["a12"], places=6)
        self.assertAlmostEqual(0.0, body["model"]["excluded_validation"]["error_mm"], places=6)
        self.assertTrue((Path(project.name) / "right_arm_web_world_to_robot_affine.json").exists())
        self.assertEqual(commands_before_fit, self.arm.commands)

    def test_height_layer_create_rejects_nonfinite_values_before_store_access(self):
        for raw_z, approach_z in (("NaN", "10"), ("10", "Infinity")):
            response = self.client.post("/api/arms/right/height-layers", content=(
                '{"workstation_id":"cell","revision":"active","raw_z_mm":'
                f'{raw_z},"approach_z_mm":{approach_z}'
            ), headers={"content-type": "application/json"})
            self.assertEqual(422, response.status_code)

    def test_height_layer_fit_rejects_nonfinite_stored_height_before_response(self):
        profile = self.store.read_revision("cell", "right", "active")
        profile["teaching_points"] = [
            {"id": f"V{index}", "world_x_mm": index, "world_y_mm": index + 1,
             "cartesian": {"x": index, "y": index, "z": 10, "a": 0, "b": 0, "c": 0}}
            for index in range(1, 6)
        ]
        profile["height_layers"] = [{"id": "z-10", "raw_z_mm": 10, "approach_z_mm": float("nan")}]
        self.store.profile = profile
        response = self.client.post("/api/arms/right/height-layers/z-10/fit", json={
            "workstation_id": "cell", "revision": "active", "teaching_point_ids": ["V1", "V2", "V3", "V4"],
            "validation_point_id": "V5",
        })

        self.assertEqual(422, response.status_code)

    def test_connection_and_initialization_are_rejected_while_motion_lock_is_held(self):
        motion = MotionService(lambda _profile: self.hardware.arm)
        client = self.client.__class__(create_app(store=FakeStore(self.temporary_directory.name), hardware=self.hardware, motion=motion))
        try:
            with self._motion_lock_held(motion):
                connect = client.post("/api/hardware/connect", json={"port": "COM5", "confirmed": True})
                initialize = client.post(
                    "/api/hardware/initialize",
                    json={"port": "COM5", "confirmed": True, "workspace_clear": True},
                )
                unlock = client.post("/api/hardware/unlock", json={"confirmed": True})
                home = client.post("/api/hardware/home", json={"confirmed": True, "workspace_clear": True})
        finally:
            client.close()

        self.assertEqual(409, connect.status_code)
        self.assertEqual(409, initialize.status_code)
        self.assertEqual(409, unlock.status_code)
        self.assertEqual(409, home.status_code)
        self.assertEqual([], self.hardware.connected_ports)
        self.assertEqual([], self.arm.commands)

    def test_hardware_connection_does_not_replace_an_arm_while_motion_lock_is_held(self):
        factory_ports = []
        hardware = HardwareManager(lambda _index: None, lambda: [], arm_factory=lambda port: factory_ports.append(port))
        motion = MotionService(lambda _profile: hardware.arm)

        with self._motion_lock_held(motion):
            with self.assertRaises(MotionLockedError):
                hardware.connect_arm("COM5")

        self.assertEqual([], factory_ports)

    def test_rescan_does_not_release_handles_while_motion_lock_is_held(self):
        camera, arm = ReleaseTrackingHandle(), ReleaseTrackingHandle()
        camera_factory_calls = []
        hardware = HardwareManager(
            lambda index: camera_factory_calls.append(index), lambda: [], arm_factory=lambda _port: arm
        )
        hardware.camera, hardware._camera_index = camera, 0
        hardware.arm, hardware._arm_identity = arm, "com5"
        motion = MotionService(lambda _profile: hardware.arm)

        with self._motion_lock_held(motion):
            with self.assertRaises(MotionLockedError):
                hardware.rescan()

        self.assertEqual(0, camera.release_calls)
        self.assertEqual(0, arm.close_calls)
        self.assertEqual([], camera_factory_calls)

    def test_close_does_not_release_handles_while_motion_lock_is_held(self):
        camera, arm = ReleaseTrackingHandle(), ReleaseTrackingHandle()
        hardware = HardwareManager(lambda _index: camera, lambda: [], arm_factory=lambda _port: arm)
        hardware.camera, hardware._camera_index = camera, 0
        hardware.arm, hardware._arm_identity = arm, "com5"
        motion = MotionService(lambda _profile: hardware.arm)

        with self._motion_lock_held(motion):
            with self.assertRaises(MotionLockedError):
                hardware.close()

        self.assertEqual(0, camera.release_calls)
        self.assertEqual(0, arm.close_calls)

    def test_lifespan_shutdown_leaves_handles_intact_when_motion_lock_is_held(self):
        camera, arm = ReleaseTrackingHandle(), ReleaseTrackingHandle()
        hardware = HardwareManager(lambda _index: camera, lambda: [], arm_factory=lambda _port: arm)
        hardware.camera, hardware._camera_index = camera, 0
        hardware.arm, hardware._arm_identity = arm, "com5"
        motion = MotionService(lambda _profile: hardware.arm)
        app = create_app(store=FakeStore(self.temporary_directory.name), hardware=hardware, motion=motion)

        with self._motion_lock_held(motion):
            with self.client.__class__(app):
                pass

        self.assertEqual(0, camera.release_calls)
        self.assertEqual(0, arm.close_calls)


if __name__ == "__main__":
    unittest.main()
