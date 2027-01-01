import json
import tempfile
import unittest
from pathlib import Path

from robot_control_web.cloud_outbox import CloudOutbox, REPORT_TOPIC, read_outbox_status


class CloudOutboxTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "outbox.sqlite3"
        self.now = 10.0
        self.outbox = self.open_outbox()
        self.calls = []

    def open_outbox(self, *, enabled=True):
        return CloudOutbox(self.path, enabled=enabled, clock=lambda: self.now)

    def enqueue(self, **changes):
        event = {
            "system_id": "machine-A",
            "run_id": "run-1",
            "item_id": "track-13",
            "status": "NG",
            "product": "立可帶",
            "timestamp": "2026-12-13T10:20:30+08:00",
            "mode": "live",
        }
        return self.outbox.enqueue(**{**event, **changes})

    def acknowledge(self, topic, payload, **options):
        self.calls.append((topic, json.loads(payload), options))
        return True

    def test_disabled_defaults_to_no_files_no_send(self):
        path = self.path.parent / "missing" / "disabled.sqlite3"
        self.outbox = CloudOutbox(path)
        self.assertFalse(self.outbox.status()["enabled"])
        self.assertIsNone(self.enqueue())
        self.assertIsNone(self.outbox.send_next(self.acknowledge))
        self.assertFalse(path.parent.exists())
        self.assertEqual(self.calls, [])

    def test_disabled_status_can_read_existing_queue(self):
        self.enqueue()
        self.outbox = self.open_outbox(enabled=False)
        self.assertEqual(self.outbox.status()["pending"], 1)
        self.assertIsNone(self.outbox.send_next(self.acknowledge))

    def test_standalone_reader_reports_absent_without_creating_a_directory(self):
        path = self.path.parent / "missing" / "disabled.sqlite3"
        snapshot = read_outbox_status(path)
        self.assertEqual(snapshot["source"], "absent")
        self.assertFalse(snapshot["enabled"])
        self.assertIsNone(snapshot["counts"])
        self.assertFalse(path.parent.exists())

    def test_standalone_reader_counts_an_existing_queue_without_enabling_it(self):
        self.enqueue()
        snapshot = read_outbox_status(self.path)
        self.assertEqual(snapshot["source"], "sqlite")
        self.assertFalse(snapshot["enabled"])
        self.assertEqual(snapshot["counts"]["pending"], 1)
        self.assertIsNone(snapshot["database_ack"])

    def test_contract_and_ack_scope(self):
        report_id = self.enqueue(image_url="https://quality.example.test/images/one.jpg")
        result = self.outbox.send_next(self.acknowledge)
        self.assertEqual(self.calls, [(REPORT_TOPIC, {
            "system_id": "machine-A",
            "id": report_id,
            "status": "NG",
            "product": "立可帶",
            "timestamp": "2026-12-13T02:20:30.000Z",
            "image_url": "https://quality.example.test/images/one.jpg",
        }, {"qos": 1, "retain": False, "timeout_s": 10.0})])
        self.assertEqual(result["state"], "broker_ack")
        self.assertIsNone(result["database_ack"])
        self.assertIsNone(self.outbox.status()["database_ack"])
        self.assertEqual(self.outbox.status()["broker_ack"], 1)
        self.assertIsNone(self.outbox.send_next(self.acknowledge))

    def test_ok_without_optional_image(self):
        self.enqueue(status="OK")
        self.outbox.send_next(self.acknowledge)
        self.assertEqual(self.calls[0][1]["status"], "OK")
        self.assertNotIn("image_url", self.calls[0][1])

    def test_dry_sim_and_check_are_skipped(self):
        for mode in ("dry", "sim", "check"):
            with self.subTest(mode=mode):
                self.assertIsNone(self.enqueue(mode=mode))
        self.assertEqual(self.outbox.status()["pending"], 0)

    def test_unfinished_and_undecided_are_skipped(self):
        for status in ("PENDING", "UNDECIDED", "未判定"):
            with self.subTest(status=status):
                self.assertIsNone(self.enqueue(status=status))
        self.assertEqual(self.outbox.status()["pending"], 0)

    def test_identity_is_stable_and_first_payload_is_preserved(self):
        report_id = self.enqueue()
        self.outbox = self.open_outbox()
        self.assertEqual(report_id, self.enqueue(status="OK", product="other"))
        self.assertEqual(self.outbox.status()["pending"], 1)
        self.outbox.send_next(self.acknowledge)
        self.assertEqual(self.calls[0][1]["status"], "NG")
        self.assertEqual(self.enqueue(), report_id)
        self.assertIsNone(self.outbox.send_next(self.acknowledge))

    def test_same_item_is_distinct_across_runs_and_systems(self):
        items = [self.enqueue(), self.enqueue(run_id="run-2"), self.enqueue(system_id="machine-B")]
        self.assertEqual(len(set(items)), 3)
        self.assertEqual(self.outbox.status()["pending"], 3)

    def test_identity_fields_are_unambiguous(self):
        self.assertNotEqual(self.enqueue(run_id="a-b", item_id="c"), self.enqueue(run_id="a", item_id="b-c"))

    def test_validation_rejects_malformed_events(self):
        for changes in (
            {"system_id": " "}, {"system_id": "機" * 101}, {"run_id": ""},
            {"item_id": "line\nbreak"}, {"product": "🍎" * 51}, {"status": "maybe"},
            {"mode": "test"}, {"timestamp": "2026-12-13T10:20:30"},
            {"timestamp": "today"}, {"image_url": "//other.example.test/item.jpg"},
            {"image_url": "https://user@quality.example.test/item.jpg"},
            {"image_url": "file:///C:/debug/item.jpg"},
            {"image_url": "http://example.test/item.jpg"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.enqueue(**changes)
        self.assertEqual(self.outbox.status()["pending"], 0)

    def test_site_relative_image_is_allowed(self):
        self.enqueue(image_url="/snapshots/item.jpg")
        self.outbox.send_next(self.acknowledge)
        self.assertEqual(self.calls[0][1]["image_url"], "/snapshots/item.jpg")

    def test_network_offline_retries_after_reopening(self):
        attempted = []

        def offline(topic, payload, **options):
            attempted.append(json.loads(payload))
            raise ConnectionError("simulated offline")

        report_id = self.enqueue()
        result = self.outbox.send_next(offline)
        self.assertEqual(result["state"], "retry_wait")
        self.assertEqual(result["last_error"], "transport_unavailable")
        self.outbox = self.open_outbox()
        self.assertEqual(self.outbox.status()["retry_wait"], 1)
        self.assertIsNone(self.outbox.send_next(self.acknowledge))
        self.now += 1
        result = self.outbox.send_next(self.acknowledge)
        self.assertEqual((result["id"], result["attempts"], result["state"]), (report_id, 2, "broker_ack"))
        self.assertEqual(attempted, [self.calls[0][1]])

    def test_pending_survives_reopening_before_first_attempt(self):
        report_id = self.enqueue()
        self.outbox = self.open_outbox()
        self.assertEqual(self.outbox.status()["pending"], 1)
        self.assertEqual(self.outbox.send_next(self.acknowledge)["id"], report_id)

    def test_timeout_is_visible_and_retries(self):
        def times_out(topic, payload, **options):
            self.assertEqual(options["timeout_s"], 0.1)
            raise TimeoutError

        self.enqueue()
        result = self.outbox.send_next(times_out, timeout_s=0.1)
        self.assertEqual(result["last_error"], "timeout")
        self.assertEqual(self.outbox.status()["retry_errors"], {"timeout": 1})
        self.now += 1
        self.assertEqual(self.outbox.send_next(self.acknowledge)["state"], "broker_ack")
        self.assertEqual(self.outbox.status()["retry_errors"], {})

    def test_only_explicit_true_is_ack_and_backoff_increases(self):
        report_id = self.enqueue()
        for advance, return_value in ((0, 1), (1, False), (2, None)):
            self.now += advance
            outcome = self.outbox.send_next(lambda *_, **__: return_value)
            self.assertEqual(outcome["last_error"], "broker_ack_missing")
        self.now += 3
        self.assertIsNone(self.outbox.send_next(self.acknowledge))
        self.now += 1
        self.assertEqual(self.outbox.send_next(self.acknowledge)["id"], report_id)

    def test_timed_row_does_not_block_a_second_item(self):
        self.enqueue()
        self.outbox.send_next(lambda *_, **__: False)
        report_id = self.enqueue(item_id="track-14")
        self.assertEqual(self.outbox.send_next(self.acknowledge)["id"], report_id)

    def test_live_claim_prevents_double_send(self):
        self.enqueue()
        second = self.open_outbox()

        def during_publish(*args, **options):
            self.assertEqual(second.status()["in_flight"], 1)
            self.assertIsNone(second.send_next(self.acknowledge))
            return self.acknowledge(*args, **options)

        self.assertEqual(self.outbox.send_next(during_publish)["state"], "broker_ack")
        self.assertEqual(len(self.calls), 1)

    def test_crash_recovery_uses_the_original_id_after_lease(self):
        def interruption(*args, **options):
            raise KeyboardInterrupt

        report_id = self.enqueue()
        with self.assertRaises(KeyboardInterrupt):
            self.outbox.send_next(interruption, timeout_s=1.0)
        self.outbox = self.open_outbox()
        self.assertEqual(self.outbox.status()["in_flight"], 1)
        self.assertIsNone(self.outbox.send_next(self.acknowledge))
        self.now += 6
        result = self.outbox.send_next(self.acknowledge)
        self.assertEqual((result["id"], result["attempts"]), (report_id, 2))

    def test_expired_claim_cannot_overwrite_new_claim(self):
        self.enqueue()
        second = self.open_outbox()

        def late_timeout(*args, **options):
            self.now += 6
            self.assertEqual(second.send_next(self.acknowledge)["state"], "broker_ack")
            raise TimeoutError

        self.assertEqual(self.outbox.send_next(late_timeout, timeout_s=1.0)["state"], "lease_expired")
        self.assertEqual(self.outbox.status()["broker_ack"], 1)

    def test_unexpected_transport_error_leaves_row_retriable(self):
        def broken_transport(*args, **options):
            raise RuntimeError("transport adapter bug")

        self.enqueue()
        with self.assertRaises(RuntimeError):
            self.outbox.send_next(broken_transport)
        self.assertEqual(self.outbox.status()["retry_errors"], {"transport_error": 1})

    def test_bad_timeout_does_not_claim_a_row(self):
        self.enqueue()
        with self.assertRaises(ValueError):
            self.outbox.send_next(self.acknowledge, timeout_s=float("nan"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.outbox.status()["pending"], 1)


if __name__ == "__main__":
    unittest.main()

