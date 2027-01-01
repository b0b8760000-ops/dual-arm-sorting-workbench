"""Bounded offline planning/replay API. This module has no hardware dependency.

Tasks are session records, not physical jobs. Replay advances only stored,
server-computed joint samples; no timer, worker, or SDK dispatch runs here.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from threading import Lock, RLock
from uuid import uuid4
from .physical_motion import timed_sample, validate_motion

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_SAMPLES = 50000
TERMINAL = {"simulation_completed", "cancelled"}


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _json_safe(value, depth=0):
    if depth > 32:
        raise ValueError("JSON nesting exceeds 32 levels.")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("All JSON numbers must be finite.")
    if isinstance(value, dict):
        for child in value.values():
            _json_safe(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _json_safe(child, depth + 1)


async def _body(request):
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > MAX_JSON_BYTES:
            raise HTTPException(413, "Planning JSON exceeds the 4 MiB limit.")
        raw.extend(part)
    try:
        payload = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON number.")))
        if not isinstance(payload, dict):
            raise ValueError("Planning request must be a JSON object.")
        _json_safe(payload)
        return payload
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        raise HTTPException(422, str(error)) from error


def _request(payload):
    if not isinstance(payload, dict) or set(payload) - {"product", "ruler_s", "belt_inset", "scene_revision", "model_revision", "motion"}:
        raise HTTPException(422, "Only product, ruler_s, belt_inset and revisions are accepted.")
    if payload.get("product") not in ("correction_tape", "eraser"):
        raise HTTPException(422, "product must be correction_tape or eraser.")
    result = {"product": payload["product"]}
    for key, bounds in (("ruler_s", (0, 1480)), ("belt_inset", (0, 300))):
        value = payload.get(key)
        if not _finite(value) or not bounds[0] <= value <= bounds[1]:
            raise HTTPException(422, f"{key} must be a finite number between {bounds[0]} and {bounds[1]}.")
        result[key] = float(value)
    if 'motion' in payload:
        try:result['motion']=validate_motion(payload['motion'],allow_missing=True)
        except ValueError as error:raise HTTPException(422,str(error)) from error
    return result


def _validate_plan(plan):
    """Validate replay shape, including uploads whose samples are discarded."""
    if not isinstance(plan, dict) or plan.get("schema") != "mirobot-plan/v1" or not isinstance(plan.get("success"), bool):
        raise HTTPException(422, "Expected mirobot-plan/v1 with a boolean success field.")
    stages = plan.get("stages")
    if not isinstance(stages, list) or len(stages) > 32 or (not plan["success"] and stages):
        raise HTTPException(422, "Invalid planning stages; failed plans cannot contain a replay.")
    count = 0
    for stage in stages:
        if not isinstance(stage, dict) or not isinstance(stage.get("name"), str) or len(stage["name"]) > 100 or not isinstance(stage.get("carrying"), bool):
            raise HTTPException(422, "Invalid stage name or carrying flag.")
        angles = stage.get("angles_rad")
        if not isinstance(angles, list):
            raise HTTPException(422, "angles_rad must be a list of six-axis poses.")
        count += len(angles)
        if count > MAX_SAMPLES:
            raise HTTPException(422, "Plan exceeds the replay sample limit.")
        for pose in angles:
            if not isinstance(pose, list) or len(pose) != 6 or any(not _finite(q) for q in pose):
                raise HTTPException(422, "Each joint sample must contain six finite radians.")
    if plan["success"] and not count:
        raise HTTPException(422, "Successful plan has no replay samples.")
    return count


def create_planning_router(service=None, *, service_factory=None, max_tasks=50):
    """Inject a pure PlanningService; resolve the default lazily on first use."""
    router = APIRouter(prefix="/api/planning", tags=["offline planning"])
    tasks = {}
    lock = RLock()
    service_lock = RLock()
    planning_gate = Lock()
    if not isinstance(max_tasks, int) or not 1 <= max_tasks <= 100:
        raise ValueError("max_tasks must be between 1 and 100.")

    def planner():
        nonlocal service
        with service_lock:
            if service is None:
                if service_factory:
                    service = service_factory()
                else:
                    from .planning import PlanningService
                    service = PlanningService()
            return service

    def revisions():
        current = planner()
        scene = current.scene
        return {"scene_revision": getattr(current, "scene_revision", scene.get("revision")),
                "model_revision": getattr(current, "model_revision", scene.get("model_revision"))}

    def current(payload, *, required=False):
        expected = revisions()
        for key, value in expected.items():
            if (required or key in payload) and payload.get(key) != value:
                raise HTTPException(409, f"Stale {key}; reload the shared scene and replan.")
        return expected

    def compute_unlocked(payload):
        selected = _request(payload)
        expected = current(payload)
        result = deepcopy(planner().plan(selected))
        _json_safe(result)
        _validate_plan(result)
        if any(result.get(key) != value for key, value in expected.items()):
            raise HTTPException(409, "Planner assets changed during planning; replan.")
        # Neither uploaded data nor a planner implementation can certify hardware.
        result.update(physical_approval=False, hardware_commands=0, actual_pick_verified=False)
        return result

    def compute(payload):
        if not planning_gate.acquire(blocking=False):
            raise HTTPException(409, "Planner is busy; wait for the current calculation.")
        try:
            return compute_unlocked(payload)
        finally:
            planning_gate.release()

    def find(task_id):
        if task_id not in tasks:
            raise HTTPException(404, "Planning task was not found in this server session.")
        return tasks[task_id]

    def public(task, *, with_plan=False):
        result = {key: deepcopy(value) for key, value in task.items() if key not in ("plan", "fingerprint", "idempotency_key")}
        if with_plan:
            result["plan"] = deepcopy(task["plan"])
        return result

    @router.get("/scene")
    def scene():
        model = getattr(planner(), "model", {})
        return {"scene": deepcopy(planner().scene), **revisions(), "physical_approval": False,
                "hardware_commands": 0, "history_scope": "server_session", "max_tasks": max_tasks,
                "joint_limits": [{"name": joint["name"], **deepcopy(joint["limit"])}
                                 for joint in model.get("definition", {}).get("joints", []) if "limit" in joint],
                "execution_lock": "Trusted TCP/base calibration, J2 limits, and hardware abort evidence are unavailable."}

    @router.post("/plan")
    async def plan(request: Request):
        payload = await _body(request)
        return await run_in_threadpool(compute, payload)

    @router.post("/import")
    async def import_plan(request: Request):
        uploaded = await _body(request)
        def recompute():
            current(uploaded, required=True)
            _validate_plan(uploaded)
            # Discard all uploaded samples, claims, and runtime configuration.
            selected = _request(uploaded.get("request"))
            return compute({**selected, **revisions()})
        return await run_in_threadpool(recompute)

    @router.get("/tasks")
    def history():
        with lock:
            return {"history_scope": "server_session", "max_tasks": max_tasks,
                    "tasks": [public(task) for task in reversed(list(tasks.values()))]}

    @router.get("/tasks/{task_id}")
    def get_task(task_id: str):
        with lock:
            return public(find(task_id), with_plan=True)

    @router.post("/tasks")
    async def create_task(request: Request):
        payload = await _body(request)
        if set(payload) - {"request", "scene_revision", "model_revision", "idempotency_key"}:
            raise HTTPException(422, "Task accepts only a request, revisions, and optional idempotency_key.")
        selected = _request(payload.get("request"))
        key = payload.get("idempotency_key")
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 80):
            raise HTTPException(422, "idempotency_key must contain 1 to 80 characters.")
        def create():
            if not planning_gate.acquire(blocking=False):
                raise HTTPException(409, "Planner is busy; wait for the current calculation.")
            try:
                expected = current(payload, required=True)
                fingerprint = json.dumps({**selected, **expected}, sort_keys=True)
                with lock:
                    for task in tasks.values():
                        if key and task["idempotency_key"] == key:
                            if task["fingerprint"] != fingerprint:
                                raise HTTPException(409, "idempotency_key belongs to a different request.")
                            return public(task, with_plan=True)
                        if task["fingerprint"] == fingerprint and task["state"] not in TERMINAL:
                            return public(task, with_plan=True)
                    if len(tasks) >= max_tasks and not any(task["state"] in TERMINAL for task in tasks.values()):
                        raise HTTPException(429, "Session task limit reached; cancel an existing task first.")
                result = compute_unlocked({**selected, **expected})
                if not result["success"]:
                    raise HTTPException(422, result.get("reason", "No validated route is available."))
                now = datetime.now(timezone.utc).isoformat()
                task = {"id": uuid4().hex, "state": "queued", "request": selected, **revisions(),
                        "created_at": now, "updated_at": now, "steps_done": 0,
                        "steps_total": _validate_plan(result), "sample": None, "progress": 0,
                        "duration_s": (result.get("timing") or {}).get("duration_s"), "elapsed_s": 0,
                        "replay_mode": None,
                        "hardware_commands": 0, "physical_approval": False, "actual_pick_verified": False,
                        "history_scope": "server_session", "plan": result,
                        "fingerprint": fingerprint, "idempotency_key": key}
                with lock:
                    if len(tasks) >= max_tasks:
                        removable = next(task_id for task_id, item in tasks.items() if item["state"] in TERMINAL)
                        del tasks[removable]
                    tasks[task["id"]] = task
                return public(task, with_plan=True)
            finally:
                planning_gate.release()
        return await run_in_threadpool(create)

    @router.post("/tasks/{task_id}/simulate")
    async def simulate(task_id: str, request: Request):
        payload = await _body(request)
        timed = "elapsed_s" in payload
        mode = "parameter_time" if timed else "samples"
        steps = payload.get("advance_steps", 1)
        if timed and (set(payload) != {"elapsed_s"} or not _finite(payload["elapsed_s"]) or payload["elapsed_s"] < 0):
            raise HTTPException(422, "elapsed_s must be a nonnegative finite model time.")
        if not timed and (set(payload) - {"advance_steps"} or isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 2000):
            raise HTTPException(422, "advance_steps must be an integer between 1 and 2000.")
        def advance():
            expected = revisions()
            with lock:
                task = find(task_id)
                if any(task[key] != value for key, value in expected.items()):
                    raise HTTPException(409, "Task revisions are stale; replan.")
                if task["state"] == "cancelled":
                    raise HTTPException(409, "Cancelled simulations cannot resume; create a new task.")
                if task["state"] == "simulation_completed":
                    return public(task)
                if task["replay_mode"] not in (None, mode):
                    raise HTTPException(409, "This simulation already uses a different playback mode.")
                if timed:
                    duration = task["duration_s"]
                    if not duration or not task["plan"]["timing"]["segments"]:
                        raise HTTPException(409, "This plan has no validated model timeline.")
                    task["elapsed_s"] = max(task["elapsed_s"], min(duration, payload["elapsed_s"]))
                    task["sample"] = timed_sample(task["plan"], task["elapsed_s"])
                    task["progress"] = task["elapsed_s"] / duration
                else:
                    task["steps_done"] = min(task["steps_total"], task["steps_done"] + steps)
                    index = task["steps_done"] - 1
                    for stage in task["plan"]["stages"]:
                        poses = stage["angles_rad"]
                        if index < len(poses):
                            task["sample"] = {"stage": stage["name"], "carrying": stage["carrying"],
                                              "stage_sample": index, "angles_rad": deepcopy(poses[index])}
                            break
                        index -= len(poses)
                    task["progress"] = task["steps_done"] / task["steps_total"]
                task["replay_mode"] = mode
                task["state"] = "simulation_completed" if task["progress"] == 1 else "simulating"
                task["updated_at"] = datetime.now(timezone.utc).isoformat()
                return public(task)
        return await run_in_threadpool(advance)

    @router.post("/tasks/{task_id}/cancel")
    async def cancel(task_id: str, request: Request):
        payload = await _body(request)
        if payload:
            raise HTTPException(422, "Cancel accepts an empty object.")
        def cancel_task():
            with lock:
                task = find(task_id)
                if task["state"] == "simulation_completed":
                    raise HTTPException(409, "Simulation is already complete.")
                task["state"] = "cancelled"
                task["updated_at"] = datetime.now(timezone.utc).isoformat()
                return public(task)
        return await run_in_threadpool(cancel_task)

    @router.post("/tasks/{task_id}/execute")
    async def execute(task_id: str, request: Request):
        await _body(request)
        return JSONResponse(status_code=423, content={
            "detail": "Physical execution is locked: trusted calibration and hardware abort evidence are unavailable. Software stop is not a validated hardware abort.",
            "physical_approval": False, "hardware_commands": 0, "actual_pick_verified": False,
        })

    return router
