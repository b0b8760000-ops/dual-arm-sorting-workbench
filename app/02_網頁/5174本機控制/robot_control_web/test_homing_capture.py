import json
import logging
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from robot_control_web.app import create_app
from robot_control_web.initialization import InitializationService
from robot_control_web.test_initialization_api import FakeClock, FakeHardware, FakeMotion, FakeStore
from wlkata_mirobot.wlkata_mirobot import WlkataMirobot


def frame(state, angles):
    return f"<{state},Angle(ABCDXYZ):{angles},Cartesian coordinate(XYZ RxRyRz):198,0,230,0,0,0,Pump PWM:0,Valve PWM:0,Motion_MODE:0>"


class CaptureArm:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.reads = 0
        self.commands = []
        self.logger = logging.getLogger(__name__)

    _parse_status = WlkataMirobot._parse_status

    def send_msg(self, command, *, wait_ok, wait_idle):
        self.commands.append((command, wait_ok, wait_idle))

    def send_cmd_get_status(self, *, disable_debug):
        self.reads += 1
        return next(self.replies, None)


class HomingCaptureTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.home_first = frame("Home", "11,22,33,0,44,55,66")
        self.home_second = frame("Home", "12,22,33,0,44,55,66")
        self.idle = frame("Idle", "0,0,0,0,0,0,0")
        self.arm = CaptureArm([self.idle, "ok\r\nInfo,in homing moving...", self.home_first,
                               self.home_second, self.idle, self.idle])
        self.hardware = FakeHardware(self.arm)
        self.client = TestClient(create_app(store=FakeStore(self.root), hardware=self.hardware, motion=FakeMotion(), project_root=self.root))
        self.addCleanup(self.client.close)

    def run_initialization(self, **fields):
        return self.client.post("/api/hardware/initialize",
            json={"port": "COM5", "confirmed": True, "workspace_clear": True, **fields})

    def test_opt_in_records_every_existing_reply_with_timestamps_and_command_markers(self):
        response = self.run_initialization(record_homing=True)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual([("$X", False, False), ("$H", False, False), ("M20", False, False), ("G90", False, False)], self.arm.commands)
        self.assertEqual(6, self.arm.reads)
        self.assertEqual(["COM5"], self.hardware.connected_ports)
        result = response.json()
        self.assertTrue(result["initialized"])
        capture = result["homing_capture"]
        self.assertEqual(2, capture["distinct_home_angle_frames"])
        saved = json.loads((self.root / "homing_captures" / capture["file"]).read_text(encoding="utf-8"))
        self.assertEqual("idle", saved["outcome"])
        self.assertEqual(["$X", "$H", "M20", "G90"], [marker["command"] for marker in saved["commands"]])
        samples = saved["samples"]
        self.assertEqual(["before_home", "homing", "homing", "homing", "homing", "after_home"], [s["phase"] for s in samples])
        self.assertEqual(sorted(s["elapsed_ms"] for s in samples), [s["elapsed_ms"] for s in samples])
        self.assertEqual("ok\r\nInfo,in homing moving...", samples[1]["raw_reply"])
        self.assertIsNone(samples[1]["raw_angle_fields"])
        self.assertEqual([11,22,33,0,44,55,66], samples[2]["raw_angle_fields"])
        self.assertEqual(self.home_second, samples[3]["raw_reply"])
        self.assertEqual("Home", samples[3]["controller_state"])

    def test_opt_out_keeps_existing_response_and_does_not_write_trace(self):
        response = self.run_initialization()
        self.assertEqual(200, response.status_code, response.text)
        self.assertNotIn("homing_capture", response.json())
        self.assertFalse((self.root / "homing_captures").exists())

    def test_home_again_reports_constant_angle_frames_without_counting_idle_as_motion(self):
        self.arm.replies = iter([self.idle, self.home_first, self.home_first, self.idle, self.idle])
        self.assertEqual(200, self.client.post("/api/hardware/connect",
                                             json={"port": "COM5", "confirmed": True}).status_code)
        response = self.client.post("/api/hardware/home",
            json={"confirmed": True, "workspace_clear": True, "record_homing": True})
        self.assertEqual(200, response.status_code, response.text)
        capture = response.json()["homing_capture"]
        self.assertEqual(2, capture["home_angle_frames"])
        self.assertEqual(1, capture["distinct_home_angle_frames"])
        self.assertEqual(["$H", "M20", "G90"], [command[0] for command in self.arm.commands])

    def test_timeout_keeps_partial_record_and_never_sends_mode_commands(self):
        clock = FakeClock()
        self.arm.replies = iter([self.idle, self.home_first])
        service = InitializationService(self.hardware.connect_arm, release_arm=self.hardware.close,
                                        clock=clock, sleep=clock.sleep)
        output = self.root / "homing_captures"
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            service.initialize("COM5", True, True, capture_dir=output)
        files = list(output.glob("*.json"))
        self.assertEqual(1, len(files))
        record = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual("failed", record["outcome"])
        self.assertEqual(1, record["home_angle_frames"])
        self.assertEqual(self.home_first, record["samples"][1]["raw_reply"])
        self.assertEqual(["$X", "$H"], [command[0] for command in self.arm.commands])

    def test_independent_api_records_initialization_without_the_old_checkbox(self):
        base = "/api/right-arm/model-comparison"
        started = self.client.post(f"{base}/start", json={"mode": "angles", "name": "standalone"})
        self.assertEqual(201, started.status_code, started.text)
        record_id = started.json()["id"]
        response = self.run_initialization()
        self.assertEqual(200, response.status_code, response.text)
        self.assertNotIn("homing_capture", response.json())
        self.assertEqual(6, self.arm.reads)
        self.assertEqual(422, self.client.post(f"{base}/stop?record_id=other").status_code)
        self.assertEqual(200, self.client.post(f"{base}/stop?record_id={record_id}").status_code)
        record = self.client.get(f"{base}/{record_id}/export/json").json()
        merged = [sample for sample in record["events"] if sample["kind"] == "sample"]
        self.assertEqual(5, len(merged))
        self.assertEqual(11, merged[1]["joints_deg"][3])
        self.assertEqual(self.home_first, merged[1]["raw_reply"])
        self.assertTrue(any(e["kind"] == "serial_command" and e["command"] == "$H" for e in record["events"]))

    def test_recording_cannot_skip_motion_confirmation(self):
        response = self.run_initialization(record_homing=True, workspace_clear=False)
        self.assertEqual(423, response.status_code, response.text)
        self.assertEqual([], self.hardware.connected_ports)
        self.assertEqual([], self.arm.commands)
        self.assertFalse((self.root / "homing_captures").exists())


if __name__ == "__main__":
    unittest.main()
