"""Offline router tests; no controller, camera, SDK, or live app is started."""
import copy
import unittest
from threading import Event, Thread
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient


REQUEST = {"product": "eraser", "ruler_s": 915, "belt_inset": 61}


class FakePlanner:
    def __init__(self):
        self.scene = {"revision": "scene-1", "model_revision": "model-1", "default_pick": REQUEST}
        self.calls = []

    def plan(self, request):
        self.calls.append(copy.deepcopy(request))
        return {"schema": "mirobot-plan/v1", "scene_revision": self.scene["revision"],
                "model_revision": self.scene["model_revision"], "request": request,
                "success": True, "physical_approval": False, "hardware_commands": 0,
                "stages": [{"name": "approach", "carrying": False,
                            "angles_rad": [[0] * 6, [0.1] * 6], "via": []},
                           {"name": "carry", "carrying": True,
                            "angles_rad": [[0.2] * 6], "via": []}],
                "tcp_path_mm": 123.0, "samples": 3}


class PlanningRouterTests(unittest.TestCase):
    def setUp(self):
        self.planner = FakePlanner()
        self.app = FastAPI()
        from robot_control_web.planning_tasks import create_planning_router
        self.app.include_router(create_planning_router(self.planner, max_tasks=2))
        self.client = TestClient(self.app)

    def create(self, **extra):
        return self.client.post("/api/planning/tasks", json={"request": REQUEST,
            "scene_revision": self.planner.scene["revision"], "model_revision": "model-1", **extra})

    def test_scene_and_plan_only_use_the_injected_offline_service(self):
        scene = self.client.get("/api/planning/scene").json()
        self.assertEqual(scene["scene_revision"], "scene-1")
        self.assertFalse(scene["physical_approval"])
        plan = self.client.post("/api/planning/plan", json=REQUEST)
        self.assertEqual(plan.status_code, 200)
        self.assertEqual(plan.json()["request"], REQUEST)
        self.assertEqual(self.planner.calls, [REQUEST])

    def test_import_recomputes_and_does_not_trust_angles_or_approval(self):
        uploaded = self.planner.plan(REQUEST)
        uploaded["stages"][0]["angles_rad"][0] = [99] * 6
        uploaded["physical_approval"] = True
        uploaded["hardware_commands"] = 12
        response = self.client.post("/api/planning/import", json=uploaded)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stages"][0]["angles_rad"][0], [0] * 6)
        self.assertFalse(response.json()["physical_approval"])
        self.assertEqual(response.json()["hardware_commands"], 0)

    def test_import_rejects_stale_and_invalid_nonfinite_payloads(self):
        uploaded = self.planner.plan(REQUEST)
        uploaded["scene_revision"] = "old"
        self.assertEqual(self.client.post("/api/planning/import", json=uploaded).status_code, 409)
        uploaded["scene_revision"] = "scene-1"
        uploaded["stages"][0]["angles_rad"][0] = [0, 0]
        self.assertEqual(self.client.post("/api/planning/import", json=uploaded).status_code, 422)
        self.assertEqual(self.client.post("/api/planning/plan", content='{"product":"eraser","ruler_s":1e999,"belt_inset":61}').status_code, 422)
        self.assertEqual(self.client.post("/api/planning/plan", json={**REQUEST, "ruler_s": True}).status_code, 422)
        self.assertEqual(self.client.post("/api/planning/plan", json={**REQUEST, "ruler_s": 10 ** 1000}).status_code, 422)
        uploaded["stages"][0]["angles_rad"][0] = [10 ** 1000] * 6
        self.assertEqual(self.client.post("/api/planning/import", json=uploaded).status_code, 422)

    def test_oversized_import_is_rejected_before_planning(self):
        response = self.client.post("/api/planning/import", content=b" " * (4 * 1024 * 1024 + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.planner.calls, [])

    def test_tasks_deduplicate_and_play_only_computed_stage_samples(self):
        task = self.create(idempotency_key="click-1").json()
        self.assertEqual(self.create(idempotency_key="click-1").json()["id"], task["id"])
        tick = self.client.post(f'/api/planning/tasks/{task["id"]}/simulate', json={"advance_steps": 2}).json()
        self.assertEqual(tick["state"], "simulating")
        self.assertEqual(tick["sample"]["stage"], "approach")
        self.assertEqual(tick["sample"]["angles_rad"], [0.1] * 6)
        completed = self.client.post(f'/api/planning/tasks/{task["id"]}/simulate', json={"advance_steps": 2}).json()
        self.assertEqual(completed["state"], "simulation_completed")
        self.assertEqual(completed["sample"]["stage"], "carry")
        self.assertFalse(completed["actual_pick_verified"])
        self.assertEqual(completed["hardware_commands"], 0)
        self.assertEqual(self.client.get("/api/planning/tasks").json()["history_scope"], "server_session")

    def test_queue_and_running_simulation_can_be_cancelled(self):
        task = self.create().json()
        url = f'/api/planning/tasks/{task["id"]}'
        self.assertEqual(self.client.post(url + "/cancel", json={}).json()["state"], "cancelled")
        self.assertEqual(self.client.post(url + "/simulate", json={}).status_code, 409)
        task = self.create().json()
        url = f'/api/planning/tasks/{task["id"]}'
        self.client.post(url + "/simulate", json={"advance_steps": 1})
        self.assertEqual(self.client.post(url + "/cancel", json={}).json()["state"], "cancelled")

    def test_parameter_time_keeps_imported_settings_and_samples_server_timing(self):
        from robot_control_web.physical_motion import timing_summary
        motion = dict(arm_speed_deg_s=30, arm_accel_deg_s2=70, suction_delay_s=.8,
                      release_delay_s=.4, belt_speed_mm_s=20, capture_mode="stopped")
        original = self.planner.plan
        def with_timing(request):
            plan = original(request)
            plan["stages"][1].update(name="release_position", angles_rad=[[.1] * 6])
            plan["timing"] = timing_summary(plan, request["motion"], {})
            return plan
        self.planner.plan = with_timing
        uploaded = with_timing({**REQUEST, "motion":motion})
        uploaded["timing"]["duration_s"] = 999
        imported = self.client.post("/api/planning/import", json=uploaded).json()
        task = self.create(request=imported["request"]).json()
        self.assertEqual(task["request"]["motion"], motion)
        self.assertEqual(task["duration_s"], imported["timing"]["duration_s"])
        self.assertNotEqual(task["duration_s"], 999)
        move, hold = imported["timing"]["segments"]
        url = f'/api/planning/tasks/{task["id"]}/simulate'
        halfway = self.client.post(url, json={"elapsed_s": move["end_s"] / 2}).json()
        self.assertAlmostEqual(halfway["sample"]["angles_rad"][0], .05)
        self.assertEqual(self.client.post(url, json={"advance_steps":1}).status_code, 409)
        waiting = self.client.post(url, json={"elapsed_s":hold["start_s"] + .1}).json()
        self.assertEqual(waiting["sample"]["holding"], "vacuum_release")
        self.assertEqual(waiting["sample"]["angles_rad"], [.1] * 6)
        self.assertEqual(self.client.post(url, json={"elapsed_s":0}).json()["elapsed_s"], waiting["elapsed_s"])
        done = self.client.post(url, json={"elapsed_s":1000}).json()
        self.assertEqual(done["elapsed_s"], task["duration_s"])
        self.assertEqual(done["state"], "simulation_completed")
        self.assertEqual(done["hardware_commands"], 0)

    def test_time_playback_requires_timing_and_valid_clock(self):
        task = self.create().json()
        url = f'/api/planning/tasks/{task["id"]}/simulate'
        self.assertEqual(self.client.post(url, json={"elapsed_s":.1}).status_code, 409)
        for payload in ({"elapsed_s":True}, {"elapsed_s":-1}, {"elapsed_s":1,"advance_steps":1}):
            self.assertEqual(self.client.post(url, json=payload).status_code, 422)

    def test_execute_cannot_be_unlocked_by_uploaded_evidence_or_confirmed_flag(self):
        task = self.create().json()
        response = self.client.post(f'/api/planning/tasks/{task["id"]}/execute', json={"confirmed": True, "calibration_verified": True, "abort_verified": True})
        self.assertEqual(response.status_code, 423)
        self.assertEqual(response.json()["hardware_commands"], 0)
        self.assertEqual(len(self.planner.calls), 1)
        self.assertEqual(self.client.get(f'/api/planning/tasks/{task["id"]}').json()["state"], "queued")

    def test_stale_task_cannot_play_and_store_is_bounded(self):
        task = self.create(idempotency_key="a").json()
        self.planner.scene["revision"] = "scene-2"
        self.assertEqual(self.client.post(f'/api/planning/tasks/{task["id"]}/simulate', json={}).status_code, 409)
        self.create(idempotency_key="b")
        self.planner.scene["revision"] = "scene-3"
        self.assertEqual(self.create(idempotency_key="c").status_code, 429)

    def test_busy_planner_rejects_parallel_plans_without_blocking_history_or_execute(self):
        started, release = Event(), Event()
        original = self.planner.plan
        def slow(request):
            started.set()
            release.wait(3)
            return original(request)
        self.planner.plan = slow
        responses = []
        thread = Thread(target=lambda: responses.append(self.create()))
        thread.start()
        self.assertTrue(started.wait(2))
        try:
            self.assertEqual(self.client.get("/api/planning/tasks").status_code, 200)
            self.assertEqual(self.client.post("/api/planning/plan", json=REQUEST).status_code, 409)
            self.assertEqual(self.client.post("/api/planning/tasks/missing/execute", json={}).status_code, 423)
        finally:
            release.set()
            thread.join(4)
        self.assertEqual(responses[0].status_code, 200)

    def test_real_app_registration_keeps_hardware_fakes_untouched(self):
        from robot_control_web.app import create_app
        from robot_control_web.test_initialization_api import FakeArm, FakeHardware, FakeMotion, FakeStore
        arm = FakeArm(["Idle"])
        hardware, motion = FakeHardware(arm), FakeMotion()
        with TemporaryDirectory() as folder:
            app = create_app(store=FakeStore(folder), hardware=hardware, motion=motion, planning_service=self.planner)
            client = TestClient(app)
            scene = client.get("/api/planning/scene").json()
            task = client.post("/api/planning/tasks", json={"request": REQUEST,
                "scene_revision": scene["scene_revision"], "model_revision": scene["model_revision"]}).json()
            self.assertEqual(client.post(f'/api/planning/tasks/{task["id"]}/simulate', json={"advance_steps": 3}).json()["state"], "simulation_completed")
            self.assertEqual(client.post(f'/api/planning/tasks/{task["id"]}/execute', json={"confirmed": True}).status_code, 423)
            self.assertEqual(client.post("/api/dynamic-pick/start", json={}).status_code, 423)
        self.assertEqual(hardware.connected_ports, [])
        self.assertIsNone(hardware.arm)
        self.assertIsNone(hardware.camera)
        self.assertEqual(arm.commands, [])
        self.assertEqual(arm.joint_angle_calls, [])
        self.assertEqual(arm.pump_actions, [])
        self.assertEqual(motion.dispatches, [])


if __name__ == "__main__":
    unittest.main()
