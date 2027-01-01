"""Stable Windows DirectShow camera discovery and frame capture.

OpenCV camera indices are not device identities on Windows: their order may
change. This module uses the DirectShow PnP alternative name exposed by FFmpeg
for both stable identities and capture.
"""

from __future__ import annotations

from dataclasses import dataclass
from queue import Empty, Full, Queue
import re
import shutil
import subprocess
from threading import Event, Thread
import time
from typing import Callable


_VIDEO_NAME = re.compile(r'"(?P<label>.+)" \(video\)')
_ALTERNATIVE_NAME = re.compile(r'Alternative name "(?P<path>.+)"')
MULTI_CAMERA_PREVIEW_WIDTH = 1280
MULTI_CAMERA_PREVIEW_HEIGHT = 720
MULTI_CAMERA_PREVIEW_FPS = 25


@dataclass(frozen=True)
class DirectShowCameraSource:
    camera_id: int
    label: str
    device_path: str


def _directshow_listing() -> str:
    executable = shutil.which("ffmpeg")
    if executable is None:
        return ""
    result = subprocess.run(
        [executable, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    return (result.stdout + result.stderr).decode("utf-8", errors="replace")


def _video_devices(listing: str) -> list[tuple[str, str]]:
    """Extract each video device's unique DirectShow PnP path in reported order."""
    devices: list[tuple[str, str]] = []
    pending_label: str | None = None
    seen_paths: set[str] = set()
    for line in listing.splitlines():
        match = _VIDEO_NAME.search(line)
        if match:
            pending_label = match.group("label")
            continue
        match = _ALTERNATIVE_NAME.search(line)
        if pending_label is not None and match:
            path = match.group("path")
            if path not in seen_paths:
                devices.append((pending_label, path))
                seen_paths.add(path)
            pending_label = None
    return devices


def camera_device_available(device_path: str) -> bool:
    """Verify a saved camera identity still appears in the live Windows list."""
    return any(path == device_path for _, path in _video_devices(_directshow_listing()))


class FfmpegDirectShowCamera:
    """Small VideoCapture-compatible adapter backed by one named FFmpeg input."""

    def __init__(self, source: DirectShowCameraSource, executable: str | None = None):
        executable = executable or shutil.which("ffmpeg")
        if executable is None:
            raise RuntimeError("FFmpeg is required to open named DirectShow cameras.")
        self.device_path = source.device_path
        self._frames: Queue[object] = Queue(maxsize=2)
        self._frame_sequence = 0
        self._stopped = Event()
        self._process = subprocess.Popen(
            _ffmpeg_dshow_command(executable, source),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self._reader = Thread(target=self._collect_frames, daemon=True, name=f"camera-{source.camera_id}")
        self._reader.start()

    def isOpened(self) -> bool:
        return not self._stopped.is_set() and self._process.poll() is None

    def read(self):
        ok, frame, _, _ = self.read_sample()
        return ok, frame

    def read_sample(self):
        try:
            frame, decoded_at, sequence = self._frames.get(timeout=3)
            return True, frame, decoded_at, sequence
        except Empty:
            return False, None, None, None

    def release(self):
        if self._stopped.is_set():
            return
        self._stopped.set()
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2)
        self._reader.join(timeout=1)

    def _collect_frames(self):
        import cv2
        import numpy as np

        buffer = bytearray()
        stream = self._process.stdout
        if stream is None:
            return
        while not self._stopped.is_set():
            chunk = stream.read(4096)
            if not chunk:
                return
            buffer.extend(chunk)
            while True:
                start = buffer.find(b"\xff\xd8")
                end = buffer.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                if start < 0:
                    if len(buffer) > 1:
                        del buffer[:-1]
                    break
                if end < 0:
                    if start:
                        del buffer[:start]
                    break
                encoded = bytes(buffer[start:end + 2])
                del buffer[:end + 2]
                frame = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    continue
                self._frame_sequence += 1
                sample = (frame, time.monotonic(), self._frame_sequence)
                try:
                    self._frames.put_nowait(sample)
                except Full:
                    try:
                        self._frames.get_nowait()
                    except Empty:
                        pass
                    try:
                        self._frames.put_nowait(sample)
                    except Full:
                        pass


class OpenCvDirectShowCamera:
    """VideoCapture-compatible camera opened by the DirectShow index.

    On this workstation, FFmpeg can enumerate every GENERAL WEBCAM by its PnP
    path but cannot open those devices with the requested preview options,
    while OpenCV's DirectShow index path reads all installed cameras.
    """

    def __init__(self, source: DirectShowCameraSource):
        import cv2

        self.device_path = source.device_path
        self._capture = cv2.VideoCapture(source.camera_id, cv2.CAP_DSHOW)
        self._capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, MULTI_CAMERA_PREVIEW_WIDTH)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, MULTI_CAMERA_PREVIEW_HEIGHT)
        self._capture.set(cv2.CAP_PROP_FPS, MULTI_CAMERA_PREVIEW_FPS)
        self._capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def isOpened(self) -> bool:
        return bool(self._capture.isOpened())

    def read(self):
        return self._capture.read()

    def release(self):
        self._capture.release()


def _ffmpeg_dshow_command(
    executable: str,
    source: DirectShowCameraSource,
    width: int = MULTI_CAMERA_PREVIEW_WIDTH,
    height: int = MULTI_CAMERA_PREVIEW_HEIGHT,
    fps: int = MULTI_CAMERA_PREVIEW_FPS,
) -> list[str]:
    """Build the DirectShow command used for multi-camera live preview.

    The input side intentionally does not force ``-video_size`` or
    ``-framerate``.  Several identical GENERAL WEBCAM devices on the target
    workstation enumerate correctly by PnP path but reject those input options.
    Output throttling/downscaling happens after the device has opened.
    """
    return [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "dshow",
        "-i",
        f"video={source.device_path}",
        "-an",
        "-vf",
        f"scale={width}:-2,fps={fps}",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "5",
        "pipe:1",
    ]


class DirectShowCameraCatalog:
    """Maps transient scan positions to stable PnP device identities for one app run."""

    def __init__(self, listing_provider: Callable[[], str] = _directshow_listing,
                 camera_factory: Callable[[DirectShowCameraSource], object] | None = None):
        self._listing_provider = listing_provider
        self._camera_factory = camera_factory or FfmpegDirectShowCamera
        self._ids_by_path: dict[str, int] = {}
        self._sources: dict[int, DirectShowCameraSource] = {}
        self._next_id = 0

    def refresh(self) -> list[int]:
        devices = _video_devices(self._listing_provider())
        external_devices = [(label, path) for label, path in devices if "general webcam" in label.lower()]
        if external_devices:
            names: dict[str, int] = {}
            sources: dict[int, DirectShowCameraSource] = {}
            for opencv_index, (raw_label, path) in enumerate(external_devices, start=1):
                names[raw_label] = names.get(raw_label, 0) + 1
                label = f"{raw_label} {names[raw_label]}"
                sources[opencv_index] = DirectShowCameraSource(opencv_index, label, path)
            self._sources = sources
            return list(sources)
        totals: dict[str, int] = {}
        for raw_label, _path in devices:
            totals[raw_label] = totals.get(raw_label, 0) + 1
        names: dict[str, int] = {}
        sources: dict[int, DirectShowCameraSource] = {}
        for raw_label, path in devices:
            camera_id = self._ids_by_path.get(path)
            if camera_id is None:
                camera_id = self._next_id
                self._next_id += 1
                self._ids_by_path[path] = camera_id
            names[raw_label] = names.get(raw_label, 0) + 1
            label = (f"{raw_label} {names[raw_label]}" if totals[raw_label] > 1 else raw_label)
            sources[camera_id] = DirectShowCameraSource(camera_id, label, path)
        self._sources = sources
        return list(sources)

    def label(self, camera_id: int) -> str:
        source = self._sources.get(camera_id)
        if source is None:
            raise ValueError("Camera was not discovered during the latest rescan.")
        return source.label

    def source(self, camera_id: int) -> DirectShowCameraSource:
        source = self._sources.get(camera_id)
        if source is None:
            raise ValueError("Camera was not discovered during the latest rescan.")
        return source

    def open(self, camera_id: int):
        source = self._sources.get(camera_id)
        if source is None:
            raise ValueError("Camera was not discovered during the latest rescan.")
        return self._camera_factory(source)
