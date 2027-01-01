import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.dynamic_pick_runner import DynamicPickRunner
from robot_control_web.hardware import HardwareManager
from robot_control_web.model_comparison import command_path
from robot_control_web.test_initialization_api import FakeArm, FakeCameraCatalog, FakeStore


class Arm(FakeArm):
    def __init__(self):
        super().__init__([])
        self.status.cartesian.z = 150.0
        self.status.angle.z = 0.0
        self.close_calls = 0
        self.waiting = Event()
        self.release_move = Event()
        self.hold_move = False

    def send_cmd_get_status(self, *, disable_debug):
        return "Idle"

    def send_msg(self, command, *, wait_ok, wait_idle=False):
        super().send_msg(command, wait_ok=wait_ok, wait_idle=wait_idle)
        if self.hold_move and command.startswith("M20 G91"):
            self.waiting.set()
            if not self.release_move.wait(6):
                raise RuntimeError("test move did not release")

    def close(self):
        self.close_calls += 1


class MultiArmApiTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.right, self.left = Arm(), Arm()
        self.opened = []

        def open_arm(port):
            self.opened.append(port)
            return {"COM11": self.right, "COM12": self.left}[port.upper()]

        self.hardware = HardwareManager(lambda _: None, lambda: [], arm_factory=open_arm)
        app = create_app(store=FakeStore(self.root / "store"), hardware=self.hardware,
                         camera_catalog=FakeCameraCatalog(), project_root=self.root,
                         device_key_store=SimpleNamespace(status=lambda: {"saved": False}))
        self.client = TestClient(app).__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def initialize(self, path, port):
        response = self.client.post(path, json={"port": port, "confirmed": True, "workspace_clear": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["initialized"])

    def test_prepare_arms_validates_all_ports_and_homes_in_order(self):
        path = "/api/hardware/prepare-arms"
        ports = {"left": "COM12", "right": "COM11"}
        connect = {"action": "connect", "ports": ports, "confirmed": True}
        initialize = {**connect, "action": "initialize", "workspace_clear": True}
        bad_ports = {**connect, "ports": {"right": "COM11", "left": "com11"}}
        self.assertEqual(self.client.post(path, json=bad_ports).status_code, 422)
        self.assertEqual(self.client.post(path, json=initialize).status_code, 409)
        self.assertEqual(self.opened, [])
        result = self.client.post(path, json=connect)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["completed_arms"], ["right", "left"])
        self.assertEqual(self.opened, ["COM11", "COM12"])
        self.assertEqual(self.client.post(path, json={**initialize, "workspace_clear": False}).status_code, 423)
        self.assertEqual(self.right.commands, [])
        self.assertEqual(self.left.commands, [])

        homed = []
        send_right, send_left = self.right.send_msg, self.left.send_msg

        def record_homing(arm_id, send):
            def record(command, **options):
                if command == "$H":
                    homed.append(arm_id)
                return send(command, **options)
            return record

        with patch.object(self.right, "send_msg", side_effect=record_homing("right", send_right)), \
                patch.object(self.left, "send_msg", side_effect=record_homing("left", send_left)):
            result = self.client.post(path, json=initialize)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(homed, ["right", "left"])
            self.assertEqual(self.client.post(path, json=initialize).status_code, 200)
            self.assertEqual(homed, ["right", "left"])

    def test_prepare_arms_stops_after_a_homing_error(self):
        path = "/api/hardware/prepare-arms"
        connect = {"action": "connect", "ports": {"right": "COM11", "left": "COM12"}, "confirmed": True}
        self.assertEqual(self.client.post(path, json=connect).status_code, 200)
        with patch.object(self.right, "send_msg", side_effect=RuntimeError("測試回 H 失敗")):
            result = self.client.post(path, json={**connect, "action": "initialize", "workspace_clear": True})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["failed_arm"], "right")
        self.assertEqual(result.json()["completed_arms"], [])
        self.assertEqual(self.left.commands, [])

    def test_two_ports_and_legacy_right_work_independently(self):
        self.initialize("/api/hardware/initialize", "COM11")
        duplicate = self.client.post("/api/arms/left/connect", json={"port": "com11", "confirmed": True})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertEqual(self.opened, ["COM11"])
        self.assertEqual(self.right.close_calls, 0)
        self.initialize("/api/arms/left/initialize", "COM12")
        duplicate = self.client.post("/api/arms/left/connect", json={"port": "COM11", "confirmed": True})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertEqual(self.left.close_calls, 0)
        self.assertEqual(self.client.get("/api/status").json()["initialization"]["port"], "COM11")
        self.assertEqual(self.client.get("/api/arms/left/status").json()["initialization"]["port"], "COM12")
        for path, action in (("/api/right-arm/suction", "suction_on"), ("/api/arms/left/suction", "blow")):
            response = self.client.post(path, json={"action": action, "confirmed": True})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.right.pump_actions, ["suction_on"])
        self.assertEqual(self.left.pump_actions, ["blow"])
        self.assertEqual(self.client.get("/api/arms/other/status").status_code, 404)
        self.assertEqual(self.client.get("/api/right-arm/limits").json(),
                         self.client.get("/api/arms/right/limits").json())

    def test_operating_settings_persist_and_control_the_selected_arm(self):
        self.initialize("/api/arms/left/initialize", "COM12")
        path = "/api/arms/left/operating-settings"
        right_limits = self.client.get("/api/right-arm/limits").json()
        settings = self.client.get(path).json()["settings"]
        settings.update(port="COM12", directions={"X": "+Y", "Y": "+X", "Z": "+Z"},
                        default_speed=15, speed_max=30, default_step=1, step_max=3)
        before = list(self.left.commands)
        self.assertEqual(self.client.post(path, json={"settings": settings}).status_code, 423)
        response = self.client.post(path, json={"confirmed": True, "settings": settings})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["applied"])
        self.assertEqual(self.left.commands, before)
        self.assertEqual(self.client.get("/api/arms/left/limits").json()["speed"]["max"], 30)
        response = self.client.post("/api/arms/left/world-cartesian-jog",
                                    json={"axis": "X", "increment_mm": 2, "confirmed": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["command"], "M20 G91 G1 Y2 F900")
        for change in ({"increment_mm": 4}, {"speed": 31}):
            blocked = self.client.post("/api/arms/left/world-cartesian-jog",
                                       json={"axis": "X", "increment_mm": 2, "confirmed": True, **change})
            self.assertEqual(blocked.status_code, 422, blocked.text)
        duplicate = {**settings, "directions": {"X": "+X", "Y": "-X", "Z": "+Z"}}
        self.assertEqual(self.client.post(path, json={"confirmed": True, "settings": duplicate}).status_code, 422)
        self.assertEqual(self.client.get(path).json()["settings"], settings)
        self.assertEqual(self.client.get("/api/right-arm/limits").json(), right_limits)
        self.assertFalse((self.root / "arms/right/operating_settings.json").exists())
        reopened = create_app(store=FakeStore(self.root / "store"), hardware=HardwareManager(lambda _: None, lambda: []),
                              camera_catalog=FakeCameraCatalog(), project_root=self.root,
                              device_key_store=SimpleNamespace(status=lambda: {"saved": False}))
        with TestClient(reopened) as client:
            self.assertEqual(client.get(path).json()["settings"], settings)
            self.assertEqual(client.get("/api/arms/left/limits").json()["max_increment"], 3)

    def test_legacy_right_wait_does_not_block_left(self):
        self.initialize("/api/hardware/initialize", "COM11")
        self.initialize("/api/arms/left/initialize", "COM12")
        self.right.hold_move = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            active = pool.submit(self.client.post, "/api/right-arm/cartesian-jog",
                                 json={"axis": "X", "increment_mm": 1, "speed": 5, "confirmed": True})
            try:
                self.assertTrue(self.right.waiting.wait(2))
                response = pool.submit(self.client.post, "/api/arms/left/suction",
                                       json={"action": "suction_off", "confirmed": True}).result(timeout=2)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.left.pump_actions, ["suction_off"])
            finally:
                self.right.release_move.set()
            self.assertEqual(active.result(timeout=2).status_code, 200)

    def test_left_busy_does_not_block_right_but_blocks_rescan_and_left(self):
        self.initialize("/api/arms/right/initialize", "COM11")
        self.initialize("/api/arms/left/initialize", "COM12")
        self.left.hold_move = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            active = pool.submit(self.client.post, "/api/arms/left/cartesian-jog",
                                 json={"axis": "X", "increment_mm": 1, "speed": 5, "confirmed": True})
            try:
                self.assertTrue(self.left.waiting.wait(2))
                for path, payload, expected in (
                    ("/api/right-arm/suction", {"confirmed": True, "action": "suction_off"}, 200),
                    ("/api/arms/left/suction", {"confirmed": True, "action": "suction_off"}, 409),
                    ("/api/hardware/rescan", {}, 409),
                ):
                    response = pool.submit(self.client.post, path, json=payload).result(timeout=2)
                    self.assertEqual(response.status_code, expected, response.text)
            finally:
                self.left.release_move.set()
            self.assertEqual(active.result(timeout=2).status_code, 200)

    def test_left_matches_right_limits_and_keeps_calibration_separate(self):
        self.initialize("/api/arms/left/initialize", "COM12")
        limits = self.client.get("/api/arms/left/limits").json()
        self.assertFalse(limits["workspace_verified"])
        right_limits = self.client.get("/api/arms/right/limits").json()
        for name in ("max_increment", "speed", "cartesian", "joints"):
            self.assertEqual(limits[name], right_limits[name])
        self.assertEqual(limits["max_increment"], 20)
        self.assertEqual(limits["speed"], {"min": 1, "max": 100})
        self.assertEqual(limits["speed"], self.client.get("/api/arms/right/limits").json()["speed"])
        before = len(self.left.commands)
        result = self.client.post("/api/arms/left/cartesian-target",
                                  json={"confirmed": True, "x": 210, "y": 0, "z": 150, "speed": 100})
        self.assertEqual(result.status_code, 423, result.text)
        result = self.client.post("/api/arms/left/cartesian-jog",
                                  json={"confirmed": True, "axis": "X", "increment_mm": 21, "speed": 100})
        self.assertEqual(result.status_code, 422, result.text)
        self.assertEqual(self.client.post("/api/arms/left/cartesian-jog", json={
            "confirmed": True, "axis": "X", "increment_mm": 2, "speed": 101,
        }).status_code, 422)
        self.assertEqual(self.client.post("/api/arms/left/joint-jog", json={
            "confirmed": True, "joint": "J1", "increment_deg": 2, "speed": 101,
        }).status_code, 422)
        self.assertEqual(len(self.left.commands), before)

        for path, values, expected_feedrate in (
            ("cartesian-jog", {"axis": "X", "increment_mm": 2}, "F1200"),
            ("cartesian-jog", {"axis": "X", "increment_mm": 2, "speed": 100}, "F6000"),
            ("joint-jog", {"joint": "J1", "increment_deg": 2, "speed": 100}, "F6000"),
        ):
            result = self.client.post(f"/api/arms/left/{path}", json={"confirmed": True, **values})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(result.json()["command"].endswith(expected_feedrate))

    def test_web_teaching_records_the_selected_arm_without_intercepting_revision_routes(self):
        right_root = self.root / "arms" / "right"
        right_root.mkdir(parents=True)
        (right_root / "MIGRATED_FROM.txt").write_text("test", encoding="utf-8")
        for name, data in (
            ("teaching_points.json", {"points": []}),
            ("world_to_robot_affine.json", {"right_sentinel": 17}),
            ("box_poses.json", {"poses": []}),
            ("vertical_workspace.json", {"right_sentinel": 19}),
        ):
            (right_root / name).write_text(json.dumps(data), encoding="utf-8")
        right_before = {path.name: path.read_bytes() for path in right_root.iterdir()}
        self.initialize("/api/hardware/initialize", "COM11")
        self.initialize("/api/arms/left/initialize", "COM12")
        self.right.status.cartesian.x = 215.0
        self.left.status.cartesian.x = 181.0
        right_commands = list(self.right.commands)
        left_commands = list(self.left.commands)
        path = "/api/arms/left/web-teaching-points"
        revision_path = "/api/arms/left/teaching-points"
        self.assertEqual(self.client.get(revision_path).status_code, 422)
        revision = self.client.get(revision_path, params={"workstation_id": "test-cell", "revision": "active"})
        self.assertEqual(revision.status_code, 200, revision.text)
        self.assertEqual(revision.json()["revision"], "active")
        self.assertEqual(revision.json()["teaching_points"], [])
        self.assertEqual(self.client.get(path).json()["points"], [])
        payload = {"point_id": "L1", "world_x_mm": 800, "world_y_mm": 250, "target_z_mm": 150}
        self.assertEqual(self.client.post(path, json=payload).status_code, 423)
        result = self.client.post(path, json={**payload, "record_confirmed": True})
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["point"]["cartesian"]["x"], 181.0)
        self.assertEqual(result.json()["source_file"], "arms/left/teaching_points.json")
        self.assertEqual([point["id"] for point in self.client.get(path).json()["points"]], ["L1"])
        self.assertEqual(self.client.get("/api/right-arm/teaching-points").json()["points"], [])
        self.assertEqual(self.right.commands, right_commands)
        self.assertEqual(self.left.commands, left_commands)
        deleted = self.client.delete(path + "/L1")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.client.get(path).json()["points"], [])
        self.assertEqual({path.name: path.read_bytes() for path in right_root.iterdir()}, right_before)

    def test_matching_limits_have_independent_mutable_data(self):
        from robot_control_web.arm_registry import arm_profiles
        cartesian = {"x": (80, 280), "y": (-190, 180), "z": (30, 260)}
        profiles = arm_profiles(self.root, cartesian)
        profiles["left"].cartesian_limits["x"] = (1, 2)
        profiles["left"].joint_limits["J1"] = (-1, 1)
        self.assertEqual(profiles["right"].cartesian_limits, cartesian)
        self.assertEqual(profiles["right"].joint_limits["J1"], (-110, 160))

    def test_migrated_right_routes_share_one_file_left_writes_its_own(self):
        right_root = self.root / "arms" / "right"
        right_root.mkdir(parents=True)
        (right_root / "MIGRATED_FROM.txt").write_text("test\n", encoding="utf-8")
        right_file = right_root / "box_poses.json"
        right_file.write_text(json.dumps({"poses": [{"grid_id": "RIGHT"}]}), encoding="utf-8")
        legacy_file = self.root / "right_arm_web_box_poses.json"
        legacy_file.write_text(json.dumps({"poses": [{"grid_id": "OLD"}]}), encoding="utf-8")
        legacy_bytes = legacy_file.read_bytes()
        expected = {"poses": [{"grid_id": "RIGHT"}], "source_file": "arms/right/box_poses.json"}
        self.assertEqual(self.client.get("/api/right-arm/box-poses").json(), expected)
        self.assertEqual(self.client.get("/api/arms/right/box-poses").json(), expected)
        self.assertEqual(self.client.get("/api/arms/left/box-poses").json()["poses"], [])
        self.initialize("/api/arms/left/initialize", "COM12")
        response = self.client.post("/api/arms/left/box-poses", json={"grid_id": "LEFT", "record_confirmed": True})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue((self.root / "arms" / "left" / "box_poses.json").is_file())
        self.assertEqual(self.client.get("/api/right-arm/box-poses").json(), expected)
        self.assertEqual(legacy_file.read_bytes(), legacy_bytes)

    def test_existing_dynamic_launcher_only_releases_right_arm(self):
        self.initialize("/api/hardware/initialize", "COM11")
        self.initialize("/api/arms/left/initialize", "COM12")
        with patch.object(DynamicPickRunner, "start", autospec=True) as start:
            response = self.client.post("/api/dynamic-run/start", json={"mode": "check"})
        self.assertEqual(response.status_code, 201, response.text)
        start.assert_called_once()
        self.assertEqual(self.right.close_calls, 1)
        self.assertEqual(self.left.close_calls, 0)
        self.assertTrue(self.client.get("/api/arms/left/status").json()["initialization"]["initialized"])

    def test_right_recording_recognizes_new_right_alias_only(self):
        self.assertTrue(command_path("/api/arms/right/cartesian-jog"))
        self.assertTrue(command_path("/api/arms/right/home"))
        self.assertFalse(command_path("/api/arms/left/cartesian-jog"))

