"""V3 timing and delivery rehearsal. No hardware or network transport is imported."""

from contextlib import closing, contextmanager
from itertools import permutations
from pathlib import Path
from typing import Annotated, Literal
import json
import sqlite3
import time

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .cloud_outbox import CloudOutbox, REPORT_TOPIC, read_outbox_status


Identifier = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9_-]+$")]
Seconds = Annotated[float, Field(ge=0, le=86400, allow_inf_nan=False, strict=True)]
Lane = Literal["L1", "L2", "L3", "L4"]
Arm = Literal["left", "right"]
LANES = {"L1": ("left", 1), "L2": ("left", 0), "L3": ("right", 0), "L4": ("right", 1)}
SIMULATED_SYSTEM = "5175-isolated-rehearsal"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Pick(Request):
    item_id: Identifier
    lane: Lane
    earliest_s: Seconds
    latest_s: Seconds
    cycle_s: Annotated[Seconds, Field(gt=0)]
    alignment_s: Seconds


class ArmReadiness(Request):
    ready_at_s: Seconds
    lane: Lane
    changeover_s: Seconds


class Batch(Request):
    batch_id: Identifier
    left: ArmReadiness
    right: ArmReadiness
    items: Annotated[list[Pick], Field(min_length=1, max_length=4)]


class PickupStart(Request):
    batch_id: Identifier
    arm: Arm
    item_id: Identifier
    started_at_s: Seconds
    evaluated_at_s: Seconds
    interlocks_at_s: Seconds
    device_ready: StrictBool
    feed_zone_clear: StrictBool
    emergency_stop_clear: StrictBool
    next_batch_permitted: StrictBool


class Verdict(Request):
    run_id: Identifier
    item_id: Identifier
    status: Literal["OK", "NG"]
    product: Annotated[str, Field(min_length=1, max_length=100)]
    timestamp: Annotated[str, Field(min_length=1, max_length=80)]


class TransportStep(Request):
    scenario: Literal["online", "offline", "ack_lost"]


def schedule(batch):
    """Evaluate explicit arrival windows in seconds from the rehearsal's time origin."""
    items = batch.items
    if len({i.item_id for i in items}) != len(items) or len({i.lane for i in items}) != len(items):
        raise ValueError("Each batch requires unique item IDs and one item per lane.")
    if any(i.latest_s < i.earliest_s for i in items):
        raise ValueError("A pickup window ends before its start.")
    result = []
    for arm, state in (("left", batch.left), ("right", batch.right)):
        if LANES[state.lane][0] != arm:
            raise ValueError(f"Initial lane is outside the {arm} arm's assignment.")
        owned = [i for i in items if LANES[i.lane][0] == arm]
        alternatives = []
        for count in range(len(owned), -1, -1):
            for order in permutations(owned, count):
                ready, lane = state.ready_at_s, state.lane
                jobs = []
                for item in order:
                    start = max(item.earliest_s, ready + item.alignment_s +
                                (state.changeover_s if lane != item.lane else 0))
                    if start > item.latest_s:
                        break
                    ready, lane = start + item.cycle_s, item.lane
                    jobs.append({
                        "item_id": item.item_id, "arm": arm, "lane": lane,
                        "planned_start_s": start, "latest_start_s": item.latest_s,
                        "planned_ready_s": ready,
                    })
                else:
                    alternatives.append(jobs)
            if alternatives:
                break
        result.extend(min(alternatives, key=lambda jobs: tuple(
            (job["planned_start_s"], LANES[job["lane"]][1], job["item_id"]) for job in jobs
        )))
    result.sort(key=lambda job: (job["planned_start_s"], job["arm"]))
    scheduled = {job["item_id"] for job in result}
    missed = [{"item_id": i.item_id, "lane": i.lane, "reason": "outside_schedule_window"}
              for i in items if i.item_id not in scheduled]
    return {"mode": "isolated", "batch_id": batch.batch_id, "scheduled": result,
            "missed": missed, "all_planned": not missed, "release_issued": False}


class DispatchRehearsal:
    def __init__(self, path, clock=time.time):
        self.root = Path(path)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ledger = self.root / "rehearsal.sqlite"
        self.outbox_path = self.root / "outbox.sqlite"
        self.outbox = CloudOutbox(self.outbox_path, enabled=True, clock=clock)
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS plans "
                       "(id TEXT PRIMARY KEY, model TEXT NOT NULL, result TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS releases "
                       "(id TEXT PRIMARY KEY, event TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS receiver "
                       "(tenant TEXT, system TEXT, id TEXT, payload TEXT, PRIMARY KEY(tenant, system, id))")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.ledger)) as db, db:
            yield db

    def store_plan(self, batch):
        result = schedule(batch)
        model = batch.model_dump()
        model["items"].sort(key=lambda item: item["item_id"])
        serialized = json.dumps(model, sort_keys=True)
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT model, result FROM plans WHERE id = ?", (batch.batch_id,)).fetchone()
            if prior:
                if prior[0] != serialized:
                    raise HTTPException(409, "The batch ID already has a different plan.")
                return json.loads(prior[1])
            db.execute("INSERT INTO plans VALUES (?, ?, ?)", (batch.batch_id, serialized, json.dumps(result)))
        return result

    def evaluate_release(self, observation):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = db.execute("SELECT result FROM plans WHERE id = ?", (observation.batch_id,)).fetchone()
            if not batch:
                raise HTTPException(404, "The batch ID has no saved rehearsal plan.")
            prior = db.execute("SELECT event FROM releases WHERE id = ?", (observation.batch_id,)).fetchone()
            if prior:
                return {"mode": "isolated", "issue_once": False, "reason": "already_issued",
                        "event": json.loads(prior[0])}

            plan = json.loads(batch[0])
            job = next((job for job in plan["scheduled"]
                        if job["item_id"] == observation.item_id and job["arm"] == observation.arm), None)
            reason = self.release_blocker(job, observation)
            if reason:
                return {"mode": "isolated", "issue_once": False, "reason": reason}

            event = observation.model_dump()
            db.execute("INSERT INTO releases VALUES (?, ?)", (observation.batch_id, json.dumps(event)))
            return {"mode": "isolated", "issue_once": True, "event": event}

    @staticmethod
    def release_blocker(job, observation):
        if job is None:
            return "pickup_does_not_match_plan"
        if not job["planned_start_s"] <= observation.started_at_s <= job["latest_start_s"]:
            return "pickup_outside_window"
        if not 0 <= observation.evaluated_at_s - observation.started_at_s <= 1:
            return "pickup_observation_not_current"
        if not 0 <= observation.evaluated_at_s - observation.interlocks_at_s <= 1:
            return "interlocks_not_current"
        if not all((observation.device_ready, observation.feed_zone_clear, observation.emergency_stop_clear,
                    observation.next_batch_permitted)):
            return "interlocks_blocked"
        return None

    def enqueue(self, verdict):
        # Synthetic input matches the final-verdict sender contract. It stays in the rehearsal outbox.
        return self.outbox.enqueue(
            system_id=SIMULATED_SYSTEM, mode="live", **verdict.model_dump())

    def transport_step(self, scenario):
        def isolated_receiver(topic, payload, *, qos, retain, timeout_s):
            if scenario == "offline":
                raise OSError("Isolated receiver unavailable")
            report = json.loads(payload)
            if topic != REPORT_TOPIC or qos != 1 or retain or report["system_id"] != SIMULATED_SYSTEM:
                raise ValueError("Unexpected isolated transport contract")
            with self.transaction() as db:
                db.execute("INSERT INTO receiver VALUES (?, ?, ?, ?) "
                           "ON CONFLICT(tenant, system, id) DO NOTHING",
                           ("isolated", report["system_id"], report["id"], payload.decode("utf-8")))
            return scenario != "ack_lost"

        result = self.outbox.send_next(
            isolated_receiver, timeout_s=1)
        return {"mode": "isolated", "delivery": result, **self.status()}

    def status(self):
        with self.transaction() as db:
            planned = db.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
            released = db.execute("SELECT COUNT(*) FROM releases").fetchone()[0]
            received = db.execute("SELECT COUNT(*) FROM receiver").fetchone()[0]
        return {"mode": "isolated", "planned_batches": planned, "release_records": released,
                "receiver_unique_reports": received, "outbox": read_outbox_status(self.outbox_path)}


def register(app: FastAPI, *, data_dir=None):
    store = DispatchRehearsal(data_dir or (Path(__file__).resolve().parent / "data" / "v3_dispatch"))

    @app.get("/api/v3/dispatch")
    def dispatch_status():
        return store.status()

    @app.post("/api/v3/dispatch/plan")
    def dispatch_plan(request: Batch):
        try:
            return store.store_plan(request)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.post("/api/v3/dispatch/release")
    def dispatch_release(request: PickupStart):
        return store.evaluate_release(request)

    @app.post("/api/v3/dispatch/reports")
    def dispatch_report(request: Verdict):
        try:
            report_id = store.enqueue(request)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {"mode": "isolated", "id": report_id}

    @app.post("/api/v3/dispatch/transport/step")
    def dispatch_delivery(request: TransportStep):
        return store.transport_step(request.scenario)
