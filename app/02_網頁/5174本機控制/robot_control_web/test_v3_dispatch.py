"""Dispatch rehearsal verifies timing, interlocks, restart and receiver consistency."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from robot_control_web.v3_dispatch import Batch, DispatchRehearsal, PickupStart, Verdict, register, schedule


def sample():
    windows = [("L3", 20, 21), ("L4", 43, 44), ("L2", 26.26, 27.26), ("L1", 49.26, 50.26)]
    return {
        "batch_id": "batch-1",
        "left": {"ready_at_s": 0, "lane": "L2", "changeover_s": 3},
        "right": {"ready_at_s": 0, "lane": "L3", "changeover_s": 3},
        "items": [
            {"item_id": lane, "lane": lane, "earliest_s": start, "latest_s": end,
             "cycle_s": 19, "alignment_s": 0.5} for lane, start, end in windows
        ],
    }


def observation(arm="right", item="L3", start=20, **updates):
    return PickupStart.model_validate({
        "batch_id": "batch-1", "arm": arm, "item_id": item, "started_at_s": start,
        "evaluated_at_s": start + 0.25, "interlocks_at_s": start + 0.25,
        "device_ready": True, "feed_zone_clear": True, "emergency_stop_clear": True,
        "next_batch_permitted": True, **updates,
    })


class TestDispatchRehearsal(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = 10
        self.store = DispatchRehearsal(self.root, clock=lambda: self.now)

    def test_feasible_staggering_schedules_four(self):
        result = schedule(Batch.model_validate(sample()))
        self.assertEqual([j["lane"] for j in result["scheduled"]], ["L3", "L2", "L4", "L1"])
        self.assertTrue(result["all_planned"])
        self.assertFalse(result["release_issued"])

    def test_right_one_lane_regression(self):
        data = sample()
        data["items"] = data["items"][:1]
        result = schedule(Batch.model_validate(data))
        self.assertTrue(result["all_planned"])
        self.assertEqual(result["scheduled"][0]["arm"], "right")

    def test_close_windows_cannot_claim_feasible(self):
        data = sample()
        data["items"][1].update(earliest_s=20.2, latest_s=21.2)
        result = self.store.store_plan(Batch.model_validate(data))
        self.assertFalse(result["all_planned"])
        self.assertEqual(result["missed"][0]["lane"], "L4")
        self.assertTrue(self.store.evaluate_release(observation())["issue_once"])

    def test_next_enumerated_order_beats_inner_first_when_required(self):
        data = sample()
        data["items"][0].update(earliest_s=20, latest_s=58)
        data["items"][1].update(earliest_s=21, latest_s=22)
        right = [job["lane"] for job in schedule(Batch.model_validate(data))["scheduled"] if job["arm"] == "right"]
        self.assertEqual(right, ["L4", "L3"])

    def test_changeover_and_alignment_consume_ready_time(self):
        data = sample()
        data["right"]["ready_at_s"] = 18
        data["right"]["lane"] = "L4"
        result = schedule(Batch.model_validate(data))
        self.assertIn("L3", [job["lane"] for job in result["missed"]])

    def test_duplicate_lanes_and_reversed_windows_are_rejected(self):
        data = sample()
        data["items"][1]["lane"] = "L3"
        with self.assertRaises(ValueError):
            schedule(Batch.model_validate(data))
        data = sample()
        data["items"][1]["latest_s"] = 7
        with self.assertRaises(ValueError):
            schedule(Batch.model_validate(data))

    def test_invalid_initial_lane_and_nonfinite_number_are_rejected(self):
        data = sample()
        data["right"]["lane"] = "L1"
        with self.assertRaises(ValueError):
            schedule(Batch.model_validate(data))
        data["right"]["ready_at_s"] = float("inf")
        with self.assertRaises(ValidationError):
            Batch.model_validate(data)

    def test_plan_is_repeatable_and_conflicts_are_rejected(self):
        data = sample()
        first = self.store.store_plan(Batch.model_validate(data))
        data["items"].reverse()
        self.assertEqual(DispatchRehearsal(self.root).store_plan(Batch.model_validate(data)), first)
        data["items"][0]["cycle_s"] += 1
        with self.assertRaisesRegex(Exception, "409"):
            self.store.store_plan(Batch.model_validate(data))

    def test_release_requires_batch_pickup_and_current_interlocks(self):
        with self.assertRaisesRegex(Exception, "404"):
            self.store.evaluate_release(observation())
        self.store.store_plan(Batch.model_validate(sample()))
        for value, expected in [
            (observation(item="L4"), "pickup_outside_window"),
            (observation(arm="left"), "pickup_does_not_match_plan"),
            (observation(feed_zone_clear=False), "interlocks_blocked"),
            (observation(emergency_stop_clear=False), "interlocks_blocked"),
            (observation(next_batch_permitted=False), "interlocks_blocked"),
            (observation(device_ready=False), "interlocks_blocked"),
            (observation(interlocks_at_s=1), "interlocks_not_current"),
            (observation(interlocks_at_s=21), "interlocks_not_current"),
            (observation(evaluated_at_s=21.1), "pickup_observation_not_current"),
        ]:
            with self.subTest(expected=expected, value=value):
                self.assertEqual(self.store.evaluate_release(value)["reason"], expected)
        self.assertEqual(self.store.status()["release_records"], 0)

    def test_interlock_cannot_be_string(self):
        with self.assertRaises(ValidationError):
            observation(feed_zone_clear="true")

    def test_left_can_trigger_and_record_survives_restart(self):
        self.store.store_plan(Batch.model_validate(sample()))
        first = self.store.evaluate_release(observation("left", "L2", 26.26))
        self.assertTrue(first["issue_once"])
        repeat = DispatchRehearsal(self.root).evaluate_release(observation("right", "L4", 43))
        self.assertFalse(repeat["issue_once"])
        self.assertEqual(repeat["event"]["arm"], "left")

    def test_concurrent_arms_only_create_one_release_record(self):
        self.store.store_plan(Batch.model_validate(sample()))
        events = [observation(), observation("left", "L2", 26.26)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.store.evaluate_release, events))
        self.assertEqual(sum(result["issue_once"] for result in results), 1)

    def test_simulated_delivery_retries_and_receiver_deduplicates(self):
        verdict = Verdict(run_id="run-1", item_id="L3", status="NG", product="eraser",
                          timestamp="2026-12-13T14:59:00+08:00")
        original = self.store.enqueue(verdict)
        self.assertEqual(self.store.enqueue(verdict), original)
        self.assertEqual(self.store.transport_step("offline")["delivery"]["state"], "retry_wait")
        self.assertEqual(self.store.status()["receiver_unique_reports"], 0)
        self.assertIsNone(self.store.transport_step("online")["delivery"])
        self.now += 1
        restarted = DispatchRehearsal(self.root, clock=lambda: self.now)
        self.assertEqual(restarted.transport_step("ack_lost")["delivery"]["state"], "retry_wait")
        self.assertEqual(restarted.status()["receiver_unique_reports"], 1)
        self.now += 2
        sent = restarted.transport_step("online")
        self.assertEqual(sent["delivery"]["state"], "broker_ack")
        self.assertEqual(sent["delivery"]["id"], original)
        self.assertIsNone(sent["delivery"]["database_ack"])
        self.assertEqual(sent["receiver_unique_reports"], 1)

    def test_api_contract_and_validation(self):
        app = FastAPI()
        register(app, data_dir=self.root)
        with TestClient(app) as client:
            base = "/api/v3/dispatch"
            self.assertEqual(client.get(base).json()["mode"], "isolated")
            self.assertEqual(client.post(base + "/plan", json=sample()).status_code, 200)
            bad = sample()
            bad["items"][0]["earliest_s"] = 500
            self.assertEqual(client.post(base + "/plan", json=bad).status_code, 422)
            result = client.post(base + "/release", json=observation().model_dump())
            self.assertTrue(result.json()["issue_once"])
            self.assertEqual(client.post(base + "/reports", json={
                "run_id": "run-1", "item_id": "L3", "status": "NG", "product": "eraser",
                "timestamp": "2026-12-13T06:59:00Z"}).status_code, 200)
            self.assertEqual(client.post(base + "/transport/step", json={
                "scenario": "online"}).json()["receiver_unique_reports"], 1)
