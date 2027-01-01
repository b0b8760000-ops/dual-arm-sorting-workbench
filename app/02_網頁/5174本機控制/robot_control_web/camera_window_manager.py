"""Launch and manage external OpenCV camera windows for the local web UI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Mapping


class CameraWindowManager:
    """Owns subprocesses that show native OpenCV camera windows.

    The browser UI stays a control panel only; this manager starts the same
    local Python/OpenCV style window that was previously launched from VSCode.
    """

    def __init__(self, python_executable: str | None = None):
        self._python_executable = python_executable or sys.executable
        self._process: subprocess.Popen | None = None

    def is_open(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def open(
        self,
        camera_ids: list[int],
        *,
        project_root: Path,
        labels: Mapping[int, str],
        sources: Mapping[int, object] | None = None,
    ) -> list[dict[str, object]]:
        script = project_root / "opencv_camera_marker_window.py"
        if not script.exists():
            raise RuntimeError(f"OpenCV camera window script was not found: {script}")

        if self._process is not None and self._process.poll() is None:
            return [{"camera_id": camera_id, "label": labels[camera_id], "status": "already_open"} for camera_id in camera_ids]

        first_camera_id = camera_ids[0]
        output_path = project_root / f"camera_{first_camera_id}_marked_points.json"
        log_path = project_root / "robot_control_web" / "camera-grid-window.log"
        error_path = project_root / "robot_control_web" / "camera-grid-window-error.log"
        stdout = log_path.open("a", encoding="utf-8")
        stderr = error_path.open("a", encoding="utf-8")
        try:
            command = [self._python_executable, str(script)]
            if sources is None:
                command.extend(["--indexes", ",".join(str(camera_id) for camera_id in camera_ids)])
            else:
                source_payload = []
                for camera_id in camera_ids:
                    source = sources.get(camera_id)
                    device_path = getattr(source, "device_path", None)
                    if not isinstance(device_path, str) or not device_path.strip():
                        raise RuntimeError(f"Camera {camera_id} has no DirectShow device path.")
                    source_payload.append({
                        "camera_id": camera_id,
                        "label": labels[camera_id],
                        "device_path": device_path,
                    })
                command.extend(["--sources-json", json.dumps(source_payload, ensure_ascii=True)])
            command.extend([
                "--label",
                " | ".join(labels[camera_id] for camera_id in camera_ids),
                "--output",
                str(output_path),
            ])
            self._process = subprocess.Popen(
                command,
                cwd=project_root,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                close_fds=True,
            )
        finally:
            stdout.close()
            stderr.close()

        return [{"camera_id": camera_id, "label": labels[camera_id], "status": "opening"} for camera_id in camera_ids]

    def close_all(self) -> dict[str, int]:
        closed = 0
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            closed = 1
        self._process = None
        return {"closed": closed}
