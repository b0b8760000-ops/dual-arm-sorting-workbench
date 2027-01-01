"""Preflight validation before launching the native OpenCV camera grid."""

from __future__ import annotations

from typing import Callable

import numpy as np

from .camera_sources import DirectShowCameraSource


class CameraValidationError(RuntimeError):
    def __init__(self, report: dict[str, object]):
        super().__init__("camera_validation_failed")
        self.code = "camera_validation_failed"
        self.report = report


class CameraOpenValidator:
    """Checks selected cameras can be opened and are not obvious duplicates."""

    def __init__(
        self,
        source_lookup: Callable[[int], DirectShowCameraSource],
        camera_factory: Callable[[DirectShowCameraSource], object],
        *,
        read_attempts: int = 5,
        duplicate_threshold: float = 1.0,
    ):
        self._source_lookup = source_lookup
        self._camera_factory = camera_factory
        self._read_attempts = read_attempts
        self._duplicate_threshold = duplicate_threshold

    def validate(self, camera_ids: list[int]) -> dict[str, object]:
        handles: dict[int, object] = {}
        report: dict[str, object] = {"ok": True, "issues": [], "warnings": [], "cameras": []}
        issues: list[dict[str, object]] = report["issues"]  # type: ignore[assignment]
        warnings: list[dict[str, object]] = report["warnings"]  # type: ignore[assignment]
        samples: dict[int, np.ndarray] = {}
        fingerprints: dict[int, np.ndarray] = {}

        try:
            sources = {camera_id: self._source_lookup(camera_id) for camera_id in camera_ids}
            for camera_id, source in sources.items():
                try:
                    handle = self._camera_factory(source)
                    handles[camera_id] = handle
                except Exception as error:
                    issues.append({"camera_id": camera_id, "code": "open_failed", "detail": str(error)})

            for camera_id, source in sources.items():
                handle = handles.get(camera_id)
                if handle is None:
                    continue
                opened = getattr(handle, "isOpened", lambda: True)
                if not bool(opened()):
                    issues.append({"camera_id": camera_id, "code": "not_open", "label": source.label})
                    continue

                frame, only_black_frames = self._read_frame(handle)
                if frame is None:
                    issues.append({"camera_id": camera_id, "code": "no_frame", "label": source.label})
                    continue
                if not self._valid_frame_shape(frame):
                    issues.append({"camera_id": camera_id, "code": "invalid_frame_shape", "label": source.label})
                    continue
                if only_black_frames:
                    warnings.append({"camera_id": camera_id, "code": "black_frame", "label": source.label})
                else:
                    fingerprints[camera_id] = self._fingerprint(frame)

                samples[camera_id] = frame
                report["cameras"].append({  # type: ignore[union-attr]
                    "camera_id": camera_id,
                    "label": source.label,
                    "device_path": source.device_path,
                    "width": int(frame.shape[1]),
                    "height": int(frame.shape[0]),
                })

            ids = list(fingerprints)
            for left_index, left_id in enumerate(ids):
                for right_id in ids[left_index + 1:]:
                    distance = float(np.mean(np.abs(fingerprints[left_id] - fingerprints[right_id])))
                    if distance <= self._duplicate_threshold:
                        issues.append({
                            "code": "duplicate_frame",
                            "camera_ids": [left_id, right_id],
                            "distance": round(distance, 4),
                        })
        finally:
            for handle in handles.values():
                release = getattr(handle, "release", None)
                if callable(release):
                    release()

        if issues:
            report["ok"] = False
            raise CameraValidationError(report)
        return report

    def _read_frame(self, handle: object):
        fallback_black_frame = None
        for _ in range(self._read_attempts):
            read = getattr(handle, "read", None)
            if not callable(read):
                return None, False
            ok, frame = read()
            if ok and frame is not None:
                array = np.asarray(frame)
                if not self._valid_frame_shape(array):
                    return array, False
                if self._is_black_frame(array):
                    fallback_black_frame = array
                    continue
                return array, False
        if fallback_black_frame is not None:
            return fallback_black_frame, True
        return None, False

    @staticmethod
    def _valid_frame_shape(frame: np.ndarray) -> bool:
        return frame.ndim in (2, 3) and frame.shape[0] > 0 and frame.shape[1] > 0

    @staticmethod
    def _is_black_frame(frame: np.ndarray) -> bool:
        gray = frame.astype(np.float32)
        if gray.ndim == 3:
            gray = gray.mean(axis=2)
        return float(gray.mean()) < 5.0 and float(gray.std()) < 3.0

    @staticmethod
    def _fingerprint(frame: np.ndarray) -> np.ndarray:
        gray = frame.astype(np.float32)
        if gray.ndim == 3:
            gray = gray.mean(axis=2)
        step_y = max(1, gray.shape[0] // 32)
        step_x = max(1, gray.shape[1] // 32)
        return gray[::step_y, ::step_x][:32, :32]


class NoopCameraOpenValidator:
    def validate(self, camera_ids: list[int]) -> dict[str, object]:
        return {"ok": True, "issues": [], "warnings": [], "cameras": [{"camera_id": camera_id} for camera_id in camera_ids]}
