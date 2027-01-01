"""Persistent, opt-in queue for the cloud's MQTT defect report contract."""

import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4


REPORT_TOPIC = "factory/defect/report"
_STATES = ("pending", "in_flight", "retry_wait", "broker_ack")


class ReportTransport(Protocol):
    def __call__(
        self, topic: str, payload: bytes, *, qos: int, retain: bool, timeout_s: float
    ) -> bool:
        """Return True only after receiving the broker's PUBACK within timeout_s."""
        ...


def _text(value, field, limit):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text.")
    value = value.strip()
    if not value or len(value.encode("utf-16-le")) // 2 > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{field} is missing, too long, or contains a control character.")
    return value


def _timestamp(value):
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.utcoffset() is None:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("timestamp must be ISO 8601 with an explicit UTC offset.") from exc
    return timestamp.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _image_url(value):
    if value is None:
        return None
    value = _text(value, "image_url", 1000)
    url = urlsplit(value)
    if "\\" not in value and (
        (value.startswith("/") and not value.startswith("//"))
        or (url.scheme == "https" and url.hostname and url.username is None)
    ):
        return value
    raise ValueError("image_url must use HTTPS or be a site-relative path.")


def read_outbox_status(path):
    """Inspect an existing SQLite queue even when the publisher is disabled."""
    path = Path(path)
    status = {"enabled": False, "source": "absent", "counts": None, "retry_errors": {}, "database_ack": None}
    if not path.is_file():
        return status
    counts = dict.fromkeys(_STATES, 0)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for state, error, total in db.execute("""
            SELECT state, last_error, COUNT(*) AS total
            FROM reports GROUP BY state, last_error
        """):
            counts[state] += total
            if state == "retry_wait":
                status["retry_errors"][error] = total
    return {**status, "source": "sqlite", "counts": counts}

class CloudOutbox:
    def __init__(self, path, *, enabled=False, clock=time.time):
        self.path = Path(path)
        self.enabled = enabled
        self._clock = clock
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db, db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS reports (
                        id TEXT PRIMARY KEY,
                        payload TEXT NOT NULL,
                        state TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at REAL NOT NULL,
                        lease_until REAL,
                        lease_token TEXT,
                        last_error TEXT
                    )
                """)
                db.execute("""
                    CREATE INDEX IF NOT EXISTS reports_schedule
                    ON reports (state, next_attempt_at, lease_until)
                """)

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(self, *, system_id, run_id, item_id, status, product, timestamp, mode, image_url=None):
        """Persist one live final verdict and return its MQTT id, or None if skipped."""
        if not self.enabled:
            return None
        if mode not in ("live", "check", "dry", "sim"):
            raise ValueError("Unrecognized run mode.")
        if mode != "live":
            return None
        if status in ("PENDING", "UNDECIDED", "未判定"):
            return None
        if status not in ("OK", "NG"):
            raise ValueError("Only final OK and NG verdicts can be reported.")
        system_id = _text(system_id, "system_id", 100)
        run_id = _text(run_id, "run_id", 200)
        item_id = _text(item_id, "item_id", 200)
        identity = json.dumps([system_id, run_id, item_id], separators=(",", ":"))
        report_id = "5174-" + hashlib.sha256(identity.encode("ascii")).hexdigest()
        event = {
            "system_id": system_id,
            "id": report_id,
            "status": status,
            "product": _text(product, "product", 100),
            "timestamp": _timestamp(timestamp),
        }
        if image_url is not None:
            event["image_url"] = _image_url(image_url)
        payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO reports (id, payload, next_attempt_at)
                VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING
            """, (report_id, payload, self._clock()))
        return report_id

    def status(self):
        """Read persisted delivery counts without opening a publisher."""
        snapshot = read_outbox_status(self.path)
        counts = snapshot["counts"] or dict.fromkeys(_STATES, 0)
        return {**snapshot, "enabled": self.enabled, **counts}

    def send_next(self, transport: ReportTransport, *, timeout_s=10.0):
        """Attempt one ready row. Return its id and lease-protected delivery state."""
        if not self.enabled:
            return None
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive.")
        now = self._clock()
        token = uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT id, payload, attempts FROM reports
                WHERE (state IN ('pending', 'retry_wait') AND next_attempt_at <= ?)
                   OR (state = 'in_flight' AND lease_until <= ?)
                ORDER BY next_attempt_at, rowid LIMIT 1
            """, (now, now)).fetchone()
            if row is None:
                return None
            attempts = row["attempts"] + 1
            db.execute("""
                UPDATE reports SET state = 'in_flight', lease_until = ?, lease_token = ?, attempts = ?
                WHERE id = ?
            """, (now + timeout_s + 5.0, token, attempts, row["id"]))

        try:
            acknowledged = transport(
                REPORT_TOPIC, row["payload"].encode("utf-8"), qos=1, retain=False, timeout_s=timeout_s
            )
            error = None if acknowledged is True else "broker_ack_missing"
        except TimeoutError:
            error = "timeout"
        except OSError:
            error = "transport_unavailable"
        except Exception:
            self._record_result(row["id"], token, attempts, "transport_error")
            raise
        return self._record_result(row["id"], token, attempts, error)

    def _record_result(self, report_id, token, attempts, error):
        state = "broker_ack" if error is None else "retry_wait"
        delay = 0 if error is None else min(300, 2 ** min(attempts - 1, 9))
        with closing(self._connect()) as db, db:
            changed = db.execute("""
                UPDATE reports SET state = ?, next_attempt_at = ?, last_error = ?,
                    lease_token = NULL, lease_until = NULL
                WHERE id = ? AND lease_token = ?
            """, (state, self._clock() + delay, error, report_id, token)).rowcount
        if not changed:
            return {"id": report_id, "state": "lease_expired"}
        return {"id": report_id, "state": state, "attempts": attempts, "last_error": error, "database_ack": None}


