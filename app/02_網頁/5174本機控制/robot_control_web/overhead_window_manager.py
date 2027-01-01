"""Own one native overhead measurement window and its read-only telemetry."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from .camera_sources import camera_device_available
from .overhead_models import BUILTIN_MAPPING


class OverheadWindowManager:
    def __init__(self, python_executable: str | None = None):
        self._python_executable = python_executable
        self._process: subprocess.Popen | None = None
        self._camera_id: int | None = None
        self._device_id: str | None = None
        self._session_id: str | None = None
        self._telemetry: Path | None = None
        self._control: Path | None = None
        self._events: Path | None = None
        self._error_log: Path | None = None
        self._mapping_file: Path | None = None
        self._last_events: tuple[int, str, str, Path] | None = None

    def is_open(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def open(self, *, camera_id: int, device_id: str, device_path: str, label: str,
             project_root: Path, model_path: Path | None = None, class_mapping: dict | None = None,
             model_id: str = "best_9", calibration_fingerprint: str = ""):
        if self.is_open():
            if self._camera_id == camera_id and self._device_id == device_id:
                return {"status": "already_open", "camera_id": camera_id, "device_id": device_id}
            raise ValueError("Close the current overhead window before selecting another camera.")
        script = project_root / "opencv_overhead_measurement_window.py"
        if not script.exists():
            raise RuntimeError(f"Overhead window script is missing: {script}")
        model = Path(model_path) if model_path is not None else project_root / "models" / "best_9.pt"
        if not model.is_file():
            raise RuntimeError(f"08 recognition model is missing: {model}")
        executable = Path(self._python_executable) if self._python_executable else project_root / ".vision-venv" / "Scripts" / "python.exe"
        if not executable.is_file():
            raise RuntimeError(f"08 vision Python is missing: {executable}")
        if not camera_device_available(device_path):
            raise RuntimeError("Selected camera is no longer connected. Rescan cameras and select the device again.")
        output_dir = project_root / "robot_control_web" / "data"
        output_dir.mkdir(parents=True, exist_ok=True)
        telemetry = output_dir / "overhead_live.json"
        control = output_dir / "overhead_close.signal"
        telemetry.unlink(missing_ok=True)
        control.unlink(missing_ok=True)
        session_id = uuid4().hex
        mapping_file = output_dir / f"overhead_mapping_{session_id}.json"
        mapping_file.write_text(json.dumps(class_mapping or BUILTIN_MAPPING, ensure_ascii=False), encoding="utf-8")
        events = output_dir / f"overhead_events_{session_id}.json"
        log = output_dir / "overhead-window.log"
        error_log = output_dir / f"overhead-window-error-{session_id}.log"
        stdout = log.open("a", encoding="utf-8")
        stderr = error_log.open("a", encoding="utf-8")
        try:
            process = subprocess.Popen([
                str(executable), str(script), "--camera-id", str(camera_id),
                "--device-id", device_id, "--device-path", device_path,
                "--label", label, "--session-id", session_id, "--telemetry", str(telemetry),
                "--events", str(events), "--model-path", str(model), "--model-id", model_id,
                "--calibration-fingerprint", calibration_fingerprint,
                "--mapping", str(mapping_file),
                "--control", str(control),
            ], cwd=project_root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, close_fds=True)
        except Exception:
            mapping_file.unlink(missing_ok=True)
            raise
        finally:
            stdout.close()
            stderr.close()
        self._process = process
        self._camera_id = camera_id
        self._device_id = device_id
        self._session_id = session_id
        self._telemetry = telemetry
        self._control = control
        self._events = events
        self._error_log = error_log
        self._mapping_file = mapping_file
        return {"status": "opening", "camera_id": camera_id, "device_id": device_id}

    def status(self, *, camera_id: int, device_id: str):
        if self._camera_id != camera_id or self._device_id != device_id:
            return {"status": "closed", "camera_id": camera_id, "device_id": device_id}
        if not self.is_open():
            exit_code = self._process.poll() if self._process is not None else 0
            detail = ""
            if exit_code and self._error_log and self._error_log.exists():
                lines = self._error_log.read_text(encoding="utf-8", errors="replace").splitlines()
                detail = lines[-1] if lines else "Vision process exited before producing a frame."
            return {"status": "error" if exit_code else "closed", "detail": detail,
                    "camera_id": camera_id, "device_id": device_id}
        if self._telemetry is None or not self._telemetry.exists():
            return {"status": "opening", "camera_id": camera_id, "device_id": device_id}
        try:
            payload = json.loads(self._telemetry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"status": "opening", "camera_id": camera_id, "device_id": device_id}
        if payload.get("session_id") != self._session_id or payload.get("camera_id") != camera_id or payload.get("device_id") != device_id:
            return {"status": "stale", "camera_id": camera_id, "device_id": device_id}
        updated = payload.get("updated_at_monotonic")
        if not isinstance(updated, (int, float)) or time.monotonic() - updated > 3:
            return {"status": "stale", "camera_id": camera_id, "device_id": device_id}
        return payload

    def events(self, *, camera_id: int, device_id: str):
        current = (self._camera_id, self._device_id, self._session_id, self._events)
        saved = current if self._events is not None and current[:2] == (camera_id, device_id) else self._last_events
        if saved is None or saved[:2] != (camera_id, device_id) or saved[3] is None:
            return {"session_id": None, "rows": [], "speed_passes": []}
        try:
            payload = json.loads(saved[3].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"session_id": saved[2], "rows": [], "speed_passes": []}
        if payload.get("session_id") != saved[2] or not isinstance(payload.get("rows"), list):
            return {"session_id": saved[2], "rows": [], "speed_passes": []}
        if not isinstance(payload.get("speed_passes", []), list):
            payload["speed_passes"] = []
        return payload

    def close(self):
        closed = 0
        if self.is_open():
            if self._control is not None:
                self._control.touch()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=2)
            closed = 1
        if self._events is not None and self._camera_id is not None and self._device_id is not None and self._session_id is not None:
            self._last_events = (self._camera_id, self._device_id, self._session_id, self._events)
        self._process = None
        self._camera_id = None
        self._device_id = None
        self._session_id = None
        self._control = None
        self._events = None
        self._error_log = None
        if self._mapping_file is not None:
            self._mapping_file.unlink(missing_ok=True)
            self._mapping_file = None
        return {"closed": closed}

    def clear_records(self):
        if self.is_open():
            raise ValueError("Close the 08 window before clearing the current count and CSV.")
        saved = self._last_events
        if saved is not None and saved[3] is not None:
            saved[3].unlink(missing_ok=True)
        self._last_events = None
        if self._events is not None:
            self._events.unlink(missing_ok=True)
            self._events = None
        self._camera_id = None
        self._device_id = None
        self._session_id = None
        self._telemetry = None
        return {"cleared": True}
