"""Persistent operator-facing names for discovered camera identities."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from typing import Any

from .camera_sources import (
    DirectShowCameraSource,
    MULTI_CAMERA_PREVIEW_FPS,
    MULTI_CAMERA_PREVIEW_HEIGHT,
    MULTI_CAMERA_PREVIEW_WIDTH,
)

CAMERA_PROFILE_FILE = "camera_profile.json"
CAMERA_CAPTURE_SETTINGS = {
    "fourcc": "MJPG",
    "width": MULTI_CAMERA_PREVIEW_WIDTH,
    "height": MULTI_CAMERA_PREVIEW_HEIGHT,
    "fps": MULTI_CAMERA_PREVIEW_FPS,
}


def camera_device_id(device_path: str) -> str:
    """Build a stable, non-guessable id from the DirectShow device path."""
    if not isinstance(device_path, str) or not device_path.strip():
        raise ValueError("device_path must be a non-empty string.")
    return hashlib.sha256(device_path.encode("utf-8")).hexdigest()[:16]


def camera_marker_filename(device_id: str) -> str:
    """Keep marker files from different USB device identities separate."""
    return f"camera_{device_id}_marked_points.json"


class CameraProfileStore:
    """Stores stable device metadata and operator display names."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / CAMERA_PROFILE_FILE

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "devices": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise RuntimeError(f"{CAMERA_PROFILE_FILE} is not valid JSON.") from error
        if not isinstance(payload, dict):
            raise RuntimeError(f"{CAMERA_PROFILE_FILE} must contain a JSON object.")
        devices = payload.setdefault("devices", {})
        if not isinstance(devices, dict):
            raise RuntimeError(f"{CAMERA_PROFILE_FILE} devices must be a JSON object.")
        payload.setdefault("version", 1)
        return payload

    def write(self, payload: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(".json.tmp")
        temporary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary_path.replace(self.path)

    def update_display_name(self, device_id: str, display_name: str) -> dict[str, str]:
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("device_id must be a non-empty string.")
        if not isinstance(display_name, str) or not display_name.strip():
            raise ValueError("display_name must be a non-empty string.")
        clean_name = display_name.strip()
        if len(clean_name) > 80:
            raise ValueError("display_name must be 80 characters or fewer.")

        payload = self.read()
        entry = payload["devices"].setdefault(device_id.strip(), {})
        if not isinstance(entry, dict):
            entry = {}
            payload["devices"][device_id.strip()] = entry
        entry["display_name"] = clean_name
        entry["updated_at"] = time.time()
        self.write(payload)
        return {"device_id": device_id.strip(), "display_name": clean_name}

    def enrich(self, source: DirectShowCameraSource, *, persist_seen: bool = False) -> dict[str, Any]:
        device_id = camera_device_id(source.device_path)
        payload = self.read()
        entry = payload["devices"].setdefault(device_id, {})
        if not isinstance(entry, dict):
            entry = {}
            payload["devices"][device_id] = entry

        custom_name = str(entry.get("display_name") or "").strip()
        display_name = custom_name or source.label
        if persist_seen:
            entry.update({
                "raw_label": source.label,
                "device_path": source.device_path,
                "last_opencv_index": source.camera_id,
                "settings": dict(CAMERA_CAPTURE_SETTINGS),
                "last_seen_at": time.time(),
            })
            self.write(payload)

        return {
            "index": source.camera_id,
            "label": display_name,
            "display_name": display_name,
            "custom_name": custom_name,
            "raw_label": source.label,
            "device_id": device_id,
            "device_path": source.device_path,
            "last_opencv_index": source.camera_id,
            "settings": dict(CAMERA_CAPTURE_SETTINGS),
        }
