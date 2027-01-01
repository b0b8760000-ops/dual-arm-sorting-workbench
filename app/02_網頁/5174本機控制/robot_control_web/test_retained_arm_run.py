import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from robot_control_web.initialization import InitializationService, InitializationSafetyError
from robot_control_web.motion import all_controller_command_guard, MotionLockedError
from robot_control_web.retained_arm_run import RetainedArmProcess, load_program


class FakeArm:
    def __init__(self):
        self.is_connected = True
        self.commands = []
        self.state = "Idle"
        self.pwm = 0
        self.fail_move = False
        self.fail_pump = False
        self.cartesian = SimpleNamespace(x=200., y=0., z=150., a=0., b=0., c=0.)

    def send_msg(self, command, **_):
        self.commands.append(command)
        if "G1 " in command:
            if self.fail_move:
                raise RuntimeError("test movement failure")
            for key, value in re.findall(r"([XYZ])(-?[\d.]+)", command):
                setattr(self.cartesian, key.lower(), float(value))

    def get_status(self, **_):
        return SimpleNamespace(state=self.state, cartesian=self.cartesian, pump_pwm=self.pwm)

    def send_cmd_get_status(self, **_):
        return self.get_status()

    def _parse_status(self, raw):
        return True, raw

    def pump_off(self):
        if self.fail_pump:
            raise RuntimeError("test pump failure")
        self.pwm = 0

    def disconnect(self):
        raise AssertionError("Normal stop must retain the serial handle")


def fixture():
    return dict(
        belt=dict(speed_mm_s=20, speed_tolerance_ratio=.15),
        timing=dict(lead_time_s=2, lock_before_s=.4, late_tolerance_s=.15,
                    vacuum_dwell_s=.3, lateral_move_s=3, tie_window_s=.5),
        vision=dict(products=["eraser"]), render=dict(enabled=False),
        link=dict(host="127.0.0.1", port=0),
        lanes=[dict(id="L3", arm="right", y_min_mm=0, y_max_mm=60, priority=0)],
        arms=dict(right=dict(enabled=True, port="TEST", pick_x_mm=800,
                             travel_speed_mm_min=3000, continuous_path=False,
                             heights_above_belt_mm=dict(hover=40, safe=100, release=80, pick=dict(eraser=14)),
                             lanes=dict(L3=dict(x=200, y=10, belt_z=30))))
    )


class RetainedRunTest(unittest.TestCase):
    def test_single_item_mode_uses_fixed_belt_on_both_arms(self):
        program = load_program(Path(__file__).resolve().parents[3] / "08_動態吸取")
        config = fixture()
        config["timing"]["use_item_speed"] = True
        config["arms"]["right"]["descend_speed_mm_min"] = 3000
        config["arms"]["left"] = dict(config["arms"]["right"], pick_x_mm=950,
                                     lanes={"L2":dict(config["arms"]["right"]["lanes"]["L3"])})
        config["lanes"].append(dict(id="L2", arm="left", y_min_mm=60, y_max_mm=120, priority=0))
        lanes = program["lanes_from_config"](config)
        table = program["ItemTable"](config, lanes, ("right","left"))
        for lane, pick_x in (("L2",950),("L3",800)):
            table.handle(dict(type="track", event_id=lane, lane=lane, product="eraser", status="PENDING",
                              x_mm=250,y_mm=50,t=100,speed_mm_s=29.6,
                              speed_full_mm_s=20.5,speed_full_span_s=1.2,speed_full_n=25))
            table.handle(dict(type="gone", event_id=lane, status="NG"))
            item = table.items[lane]
            self.assertEqual(item.state,"pending")
            self.assertEqual(item.measured_speed,29.6)
            self.assertEqual(item.speed_used,20)
            self.assertEqual(item.t_arrive,100+(pick_x-250)/20)
            self.assertTrue(program["speed_ok"](item.measured_speed,20,.15))
            side = "left" if lane == "L2" else "right"
            settings = config["arms"][side]
            points = program["arm_points"](side,settings,lanes,config)
            moves, results = [], []
            driver = SimpleNamespace(move=lambda *args:moves.append(args))
            recorder = SimpleNamespace(add=lambda *args,**kwargs:results.append((args,kwargs)))
            worker = program["ArmWorker"](side,settings,points,config,lanes,table,recorder,
                                           driver,"dry",True,program["threading"].Event())
            fire_at = item.t_arrive-worker.lead_s
            job, missed = worker.scheduler.next_job(table.items.values(),fire_at-.1)
            self.assertFalse(missed)
            self.assertIsNotNone(job)
            program["time"] = SimpleNamespace(time=lambda:fire_at,sleep=lambda _:None)
            program["sleep_until"] = lambda _:None
            worker.execute(job)
            self.assertEqual(item.state,"picked")
            self.assertEqual(moves[0][-1],"down-pick")
            self.assertEqual(results[0][0][2],"picked")
        self.assertTrue(config["timing"]["use_item_speed"])


    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.arm = FakeArm()
        self.opens = []
        self.controller = InitializationService(self.connect, status_reader=lambda arm: arm.get_status())
        self.runner = RetainedArmProcess(Path(__file__).resolve().parents[3] / "08_動態吸取",
                                         {"right": self.controller}, lambda _: self.arm)
        # A temporary stop file and result path prevent changes to runtime files.
        self.runner.stop_file = self.root / "stop"
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(fixture()), "utf-8")

    def connect(self, port):
        self.opens.append(port)
        return self.arm

    def prepare(self):
        self.runner.prepare({"right": "TEST"})
        self.runner.program["RESULT_CSV"] = self.root / "result.csv"

    def start(self, selection="right"):
        self.runner.start("arm_picker.py", ["--mode", "dry", "--arm", selection, "--home", "--yes",
                                         "--no-upload", "--skip-box", "--config", str(self.config)], "test")

    def wait_for(self, text):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if any(text in row["text"] for row in self.runner.status()["lines"]):
                return
            time.sleep(.02)
        self.fail(str(self.runner.status()))

    def tearDown(self):
        if self.runner.running():
            self.runner.stop(wait_s=5)
        self.tmp.cleanup()

    def test_three_runs_one_connection_one_home_and_manual_ready_after_each(self):
        for _ in range(3):
            self.prepare()
            self.start()
            self.wait_for("上方等待")
            self.runner.stop(wait_s=5)
            self.assertEqual(self.runner.status()["exit_code"], 0)
            self.assertTrue(self.controller.status()["initialized"])
            self.assertEqual(self.runner.recovery["state"], "ready")
        self.assertEqual(self.opens, ["TEST"])
        self.assertEqual(self.arm.commands.count("$H"), 1)
        self.assertTrue(self.arm.is_connected)

    def test_execution_lock_and_initialization_gate_hold_until_stop_finishes(self):
        self.prepare()
        self.start()
        self.wait_for("上方等待")
        self.assertFalse(self.controller.status()["initialized"])
        with self.assertRaises(MotionLockedError):
            with all_controller_command_guard():
                pass
        with self.assertRaises(RuntimeError):
            self.runner.stop(wait_s=.001)
        self.assertTrue(self.runner.running())
        self.assertFalse(self.controller.status()["initialized"])
        self.runner.stop(wait_s=5)
        with all_controller_command_guard():
            self.assertTrue(self.controller.status()["initialized"])

    def test_worker_error_does_not_restore_initialized(self):
        self.prepare()
        self.arm.fail_move = True
        self.start()
        self.wait_for("已結束（代碼 1）")
        self.assertFalse(self.controller.status()["initialized"])
        self.assertEqual(self.runner.recovery["state"], "initialization_required")

    def test_pump_error_does_not_restore_initialized(self):
        self.prepare()
        self.start()
        self.wait_for("上方等待")
        self.arm.fail_pump = True
        self.runner.stop(wait_s=5)
        self.assertFalse(self.controller.status()["initialized"])
        self.assertEqual(self.runner.status()["exit_code"], 1)

    def test_disconnected_handle_does_not_restore_initialized(self):
        self.prepare()
        token = self.runner.sessions["right"][0]
        self.arm.is_connected = False
        with self.assertRaises(InitializationSafetyError):
            self.controller.finish_dynamic_session(token, True)
        self.assertFalse(self.controller.status()["initialized"])

    def test_alarm_does_not_restore_initialized(self):
        self.prepare()
        self.start()
        self.wait_for("上方等待")
        self.arm.state = "Alarm"
        self.runner.stop(wait_s=5)
        self.assertFalse(self.controller.status()["initialized"])

    def test_both_arms_retain_their_own_handles_across_two_stops(self):
        left = FakeArm()
        left_opens = []
        def connect_left(port):
            left_opens.append(port)
            return left
        left_controller = InitializationService(connect_left, status_reader=lambda arm: arm.get_status())
        self.runner.controllers["left"] = left_controller
        self.runner.handle_for = lambda name: self.arm if name == "right" else left
        settings = fixture()
        settings["arms"]["left"] = json.loads(json.dumps(settings["arms"]["right"]))
        settings["arms"]["left"].update(port="TESTLEFT", lanes={"L2": dict(x=200, y=50, belt_z=30)})
        settings["lanes"].append(dict(id="L2", arm="left", y_min_mm=70, y_max_mm=130, priority=0))
        self.config.write_text(json.dumps(settings), "utf-8")
        for _ in range(2):
            self.runner.prepare({"right": "TEST", "left": "TESTLEFT"})
            self.runner.program["RESULT_CSV"] = self.root / "result.csv"
            self.start("both")
            self.wait_for("[left] 已在 L2 上方等待")
            self.runner.stop(wait_s=5)
            self.assertTrue(self.controller.status()["initialized"])
            self.assertTrue(left_controller.status()["initialized"])
        self.assertEqual(self.opens, ["TEST"])
        self.assertEqual(left_opens, ["TESTLEFT"])
        self.assertEqual(self.arm.commands.count("$H"), 1)
        self.assertEqual(left.commands.count("$H"), 1)

    def test_api_start_stop_start_restores_manual_pose_without_another_home(self):
        from fastapi.testclient import TestClient
        from robot_control_web.app import create_app
        from robot_control_web.hardware import HardwareManager
        from robot_control_web.profile_store import ProfileStore

        site = self.root / "web" / "site"
        site.mkdir(parents=True)
        folder = self.root / "08_動態吸取"
        folder.mkdir()
        for name in ("arm_picker.py", "dynamic_core.py"):
            shutil.copyfile(self.runner.folder / name, folder / name)
        (folder / "config.json").write_text(json.dumps(fixture()), "utf-8")
        (folder / "vision_trigger.py").write_text(
            "import sys,time\nfrom pathlib import Path\n"
            "stop=Path(sys.argv[sys.argv.index('--stop-file')+1])\n"
            "while not stop.exists():time.sleep(.01)\n", "utf-8")
        hardware = HardwareManager(lambda _: None, lambda: [], arm_factory=self.connect)
        app = create_app(project_root=site, store=ProfileStore(self.root / "profiles", project_root=site),
                         hardware=hardware, retain_arm_connection=True)
        with patch.object(self.arm, "disconnect", lambda: None), TestClient(app) as client:
            for _ in range(2):
                started = client.post("/api/dynamic-run/start", json={"mode": "dry", "confirmed": True})
                self.assertEqual(started.status_code, 201, started.text)
                self.assertEqual(client.get("/api/arms/right/teaching-pose").status_code, 409)
                stopped = client.post("/api/dynamic-run/stop", json={})
                self.assertEqual(stopped.status_code, 200, stopped.text)
                self.assertFalse(stopped.json()["busy"])
                self.assertEqual(stopped.json()["manual_recovery"]["state"], "ready")
                self.assertTrue(client.get("/api/status").json()["initialization"]["initialized"])
                pose = client.get("/api/arms/right/teaching-pose")
                self.assertEqual(pose.status_code, 200, pose.text)
                self.assertFalse(pose.json()["motion_sent"])
        self.assertEqual(self.opens, ["TEST"])
        self.assertEqual(self.arm.commands.count("$H"), 1)


if __name__ == "__main__":
    unittest.main()
