"""Read camera evidence without opening a camera or changing its lifetime."""

import base64
import json
import time

from .overhead_marker_import import read_marker_source


_JPEG_LIMIT = 8 * 1024 * 1024
_CACHE_MAX_AGE_S = 2.0


def _image_url(jpeg):
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def _unavailable(status, message):
    return {"status": status, "message": message, "frame": None}


def _latest_item_evidence(root):
    """08 stores cropped item evidence under debug_items/<session>/, never full frames."""
    folder = root / "debug_items"
    try:
        if folder.resolve().parent != root.resolve() or folder.is_symlink():
            return None
        latest = None
        for session in folder.iterdir():
            if session.is_symlink() or not session.is_dir() or session.resolve().parent != folder.resolve():
                continue
            for image in session.glob("*.jpg"):
                if image.is_symlink() or not image.is_file() or image.resolve().parent != session.resolve():
                    continue
                stat = image.stat()
                if 4 <= stat.st_size <= _JPEG_LIMIT and (latest is None or stat.st_mtime_ns > latest[0]):
                    latest = stat.st_mtime_ns, image
        if latest is not None:
            mtime, image = latest
            with image.open("rb") as handle:
                jpeg = handle.read(_JPEG_LIMIT + 1)
            if (len(jpeg) <= _JPEG_LIMIT and jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
                    and image.stat().st_mtime_ns == mtime):
                return {"image_data_url": _image_url(jpeg), "source": "08 動態吸取物品截圖（debug_items）",
                        "captured_at": None, "saved_at": mtime / 1e9, "sequence": str(mtime), "frame_size": None}
    except (OSError, RuntimeError):
        return None
    return None


def camera_tool_payload(device_id, *, project_root, config_path, cameras, peek, encode,
                        calibration_for, dynamic_running):
    if device_id == "item-evidence":
        frame = _latest_item_evidence(config_path.parent)
        if frame is None:
            return _unavailable("no_item_evidence", "目前沒有可讀取的 08 物品截圖。")
        return {"status": "item_evidence", "frame": frame}

    try:
        settings = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    dynamic_camera = settings.get("camera")
    if dynamic_running and isinstance(dynamic_camera, dict) and device_id == dynamic_camera.get("device_id"):
        return _unavailable("owned_by_dynamic", "主辨識畫面由 08 顯示在桌面視窗，08 尚未提供給網頁的全幅影像。")

    identity = next((camera for camera in cameras if camera.get("device_id") == device_id), None)
    if identity is None:
        return _unavailable("unknown_camera", "最近一次設備清單中沒有這台相機。")
    cached = peek(identity["index"], device_id=device_id) if callable(peek) else None
    if not cached or not cached[0] or cached[1] is None:
        return _unavailable("no_shared_frame", "這台相機目前沒有 V3 共享畫面。")

    _, frame, captured, sequence = cached
    age = time.monotonic() - captured
    if age > _CACHE_MAX_AGE_S:
        return _unavailable("stale_frame", "這台相機的共享畫面已停止更新。")
    jpeg = encode(frame)
    if not jpeg or len(jpeg) > _JPEG_LIMIT:
        return _unavailable("unavailable_frame", "共享畫面暫時無法讀取。")

    try:
        markers = read_marker_source(project_root, identity["index"], device_id)
    except (OSError, ValueError):
        markers = None
    try:
        calibration = calibration_for(device_id)
    except (OSError, ValueError):
        calibration = None
    if isinstance(calibration, dict):
        calibration = {field: calibration.get(field) for field in ("device_id", "frame_size", "homography")}
    lanes = settings.get("lanes")
    return {"status": "shared_frame", "device_id": device_id,
            "frame": {"image_data_url": _image_url(jpeg), "source": "V3 共用畫面快取",
                      "captured_at": time.time() - age, "sequence": sequence,
                      "frame_size": [int(frame.shape[1]), int(frame.shape[0])]},
            "calibration": calibration, "markers": markers, "lanes": lanes if isinstance(lanes, list) else []}
