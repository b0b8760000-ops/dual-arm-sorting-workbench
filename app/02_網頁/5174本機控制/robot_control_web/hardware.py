"""Hardware discovery and lifecycle ownership without motion commands."""

from contextlib import contextmanager
import time
from threading import Event, Lock, RLock, Thread
import numpy as np

from .arm_registry import ARM_IDS
from .camera_profile import camera_device_id
from .motion import all_controller_command_guard, controller_command_guard


class HardwareBusyError(RuntimeError):
    """Raised when another HardwareManager owns a requested handle."""


_ownership_lock = Lock()
_camera_owners = {}
_arm_owners = {}


class _ScanClaim:
    def __init__(self):
        self.camera = None
        self.recovery_lock = Lock()


class _PersistentCameraEntry:
    """Keep one camera handle open and cache the most recent readable frame."""

    def __init__(self, index, camera, read_interval_seconds=0.03, autostart=True):
        self.index = index
        self.camera = camera
        self.subscribers = 0
        self._read_interval_seconds = read_interval_seconds
        self._lock = Lock()
        self._stop = Event()
        self._latest = (False, None)
        self._captured_at = 0.0
        self._sequence = 0
        self._thread = None
        if autostart:
            self.start()

    def start(self):
        if self._thread is not None:
            return
        self._read_once()
        self._thread = Thread(target=self._capture_loop, daemon=True, name=f"persistent-camera-{self.index}")
        self._thread.start()

    def read_latest(self):
        with self._lock:
            return self._latest

    def read_latest_sample(self):
        with self._lock:
            return (*self._latest, self._captured_at, self._sequence)

    def release(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        self.camera.release()

    def _capture_loop(self):
        while not self._stop.is_set():
            self._read_once()
            time.sleep(self._read_interval_seconds)

    def _read_once(self):
        ok, frame = self.camera.read()
        if ok and frame is not None:
            frame = frame.copy() if hasattr(frame, "copy") else frame
            if _frame_has_decoder_corruption(frame):
                return
            with self._lock:
                self._latest = (ok, frame)
                self._captured_at = time.monotonic()
                self._sequence += 1

    def _read_startup_frame(self, attempts, interval_seconds):
        last_dark = None
        for attempt in range(max(1, attempts)):
            ok, frame = self.camera.read()
            if ok and frame is not None:
                frame = frame.copy() if hasattr(frame, "copy") else frame
                if _frame_has_decoder_corruption(frame):
                    continue
                if _frame_is_startup_black(frame):
                    last_dark = frame
                else:
                    with self._lock:
                        self._latest = (True, frame)
                        self._captured_at = time.monotonic()
                        self._sequence += 1
                    return
            if interval_seconds > 0 and attempt < attempts - 1:
                time.sleep(interval_seconds)
        if last_dark is not None:
            with self._lock:
                self._latest = (True, last_dark)
                self._captured_at = time.monotonic()
                self._sequence += 1


def _frame_has_decoder_corruption(frame):
    """Detect obvious USB/MJPEG decoder artifacts without treating dark frames as disconnected."""
    if not hasattr(frame, "shape"):
        return False
    try:
        array = np.asarray(frame)
    except Exception:
        return False
    if array.ndim < 2 or array.shape[0] < 120 or array.shape[1] < 120:
        return False
    if array.ndim == 3:
        gray = array[:, :, :3].astype(np.float32).mean(axis=2)
    else:
        gray = array.astype(np.float32)
    height = gray.shape[0]
    lower_band_start = int(height * 0.82)
    lower_band = gray[lower_band_start:]
    if lower_band.size == 0:
        return False
    bright_ratio = float((lower_band > 245).mean())
    dark_ratio = float((lower_band < 10).mean())
    row_jump = float(np.abs(np.diff(gray.mean(axis=1))).max()) if height > 1 else 0.0
    horizontal_noise = float(np.abs(np.diff(lower_band, axis=1)).mean()) if lower_band.shape[1] > 1 else 0.0
    vertical_noise = float(np.abs(np.diff(lower_band, axis=0)).mean()) if lower_band.shape[0] > 1 else 0.0
    checker_noise = min(horizontal_noise, vertical_noise)
    lower_band_checker = checker_noise > 12.0 and row_jump > 25.0 and dark_ratio < 0.85
    if lower_band_checker:
        return True
    if array.ndim == 3:
        channel_bright_ratios = [(array[:, :, channel] > 245).mean() for channel in range(3)]
        flat_color_cast = (
            sorted(channel_bright_ratios)[1] > 0.85
            and sorted(channel_bright_ratios)[0] < 0.2
            and gray.std() < 35.0
        )
        if flat_color_cast:
            return True
    return bright_ratio > 0.55 and dark_ratio < 0.2 and row_jump > 30.0 and checker_noise > 12.0


def _frame_is_startup_black(frame):
    if not hasattr(frame, "shape"):
        return False
    try:
        array = np.asarray(frame)
    except Exception:
        return False
    if array.size == 0:
        return False
    return float(array.mean()) < 2.0 and float(array.std()) < 2.0


def scan_cameras(indices, camera_factory):
    """Return usable camera indices, releasing every probe before returning."""
    found = []
    for index in indices:
        scan_claim = _ScanClaim()
        if not _claim_scan_camera(index, scan_claim):
            continue
        camera = None
        try:
            camera = camera_factory(index)
            if not camera.isOpened():
                continue
            ok, frame = camera.read()
            # A readable frame proves the device has a live capture path.  Do
            # not use image brightness as a signal test: a covered, dark, or
            # low-exposure camera is still connected and must remain selectable.
            if ok and frame is not None:
                found.append(index)
        finally:
            try:
                if camera is not None:
                    try:
                        camera.release()
                    except Exception:
                        scan_claim.camera = camera
                        raise
            finally:
                if scan_claim.camera is None:
                    _release_claim_for_owner(_camera_owners, index, scan_claim)
    return found


def recover_scanned_camera(index, force=False):
    """Retry a quarantined probe release, or explicitly discard its ownership."""
    with _ownership_lock:
        claim = _camera_owners.get(index)
    if claim is None:
        return False
    if not isinstance(claim, _ScanClaim):
        raise HardwareBusyError("camera is owned by a manager")
    with claim.recovery_lock:
        with _ownership_lock:
            if _camera_owners.get(index) is not claim:
                return False
        try:
            if claim.camera is not None:
                claim.camera.release()
        except Exception:
            if not force:
                raise
        _release_claim_for_owner(_camera_owners, index, claim)
        return True


def serial_metadata(ports_enumerator):
    """Return serial-port facts without opening a serial connection."""
    return [
        {
            "device": port.device,
            "description": port.description,
            "hwid": port.hwid,
        }
        for port in ports_enumerator()
    ]


class HardwareManager:
    """The sole owner of selected camera and arm connection handles."""

    def __init__(self, camera_factory, ports_enumerator, arm_factory=None, motion_active=None):
        self._camera_factory = camera_factory
        self._ports_enumerator = ports_enumerator
        self._arm_factory = arm_factory
        self._motion_active = motion_active or (lambda: False)
        self._transition_lock = RLock()
        self.camera = None
        self.arms = {}
        self._arm_identities = {}
        self._arm_claim_owner = {"right": self, "left": object()}
        self._camera_index = None
        self._stream_cameras = {}
        self._camera_loop_stop = Event()
        self._camera_loop_thread = None
        self._camera_startup_reads = 10
        self._camera_startup_interval_seconds = 0.08
        self.faulted = False
        self.camera_candidates = []
        self.ports = []

    @property
    def arm(self):
        return self.arms.get("right")

    @arm.setter
    def arm(self, value):
        if value is None:
            self.arms.pop("right", None)
        else:
            self.arms["right"] = value

    @property
    def _arm_identity(self):
        return self._arm_identities.get("right")

    @_arm_identity.setter
    def _arm_identity(self, value):
        self._arm_identities["right"] = value

    def select_camera(self, index):
        with self._transition_lock:
            self._release_camera()
            self._claim(_camera_owners, index, "camera")
            camera = None
            try:
                camera = self._camera_factory(index)
                if not camera.isOpened():
                    raise ValueError("camera is not open")
                self.camera = camera
                self._camera_index = index
                return camera
            except Exception:
                if camera is not None:
                    try:
                        camera.release()
                    except Exception:
                        self.camera = camera
                        self._camera_index = index
                        self.faulted = True
                        raise
                    finally:
                        if self.camera is None:
                            self._release_claim(_camera_owners, index)
                else:
                    self._release_claim(_camera_owners, index)
                raise

    def check_arm_port(self, arm_id, port):
        identity = _ownership_key(port)
        with _ownership_lock:
            owner = _arm_owners.get(identity)
            if owner is not None and owner is not self._arm_claim_owner[arm_id]:
                raise HardwareBusyError("arm is already owned")

    def connect_arm(self, arm_id="right", port=None):
        if port is None and arm_id not in ARM_IDS:  # Legacy callers pass just the right-hand port.
            arm_id, port = "right", arm_id
        if arm_id not in ARM_IDS:
            raise ValueError(f"Unknown arm: {arm_id}")
        if not isinstance(port, str) or not port.strip():
            raise ValueError("port must be a non-empty string")
        port = port.strip()
        with controller_command_guard(arm_id):
            if self._arm_factory is None:
                raise RuntimeError("arm factory is not configured")
            self.check_arm_port(arm_id, port)
            self._close_arm(arm_id)
            identity = _ownership_key(port)
            owner = self._arm_claim_owner[arm_id]
            self._claim(_arm_owners, identity, "arm", owner=owner)
            try:
                arm = self._arm_factory(port)
                if arm is None:
                    raise RuntimeError("arm factory did not return a controller")
                self._arm_identities[arm_id] = identity
                self.arms[arm_id] = arm
                return arm
            except SystemExit as error:
                self._release_claim(_arm_owners, identity, owner=owner)
                raise RuntimeError(f"Cannot open arm controller on {port}.") from error
            except Exception:
                self._release_claim(_arm_owners, identity, owner=owner)
                raise

    def release_arm(self, arm_id, force=False):
        with controller_command_guard(arm_id):
            self._close_arm(arm_id, force=force)

    def rescan_cameras(self, indices):
        with all_controller_command_guard():
            with self._transition_lock:
                self._ensure_not_moving()
                self._release_selected_handles()
                self.camera_candidates = scan_cameras(indices, self._camera_factory)
                return list(self.camera_candidates)

    def rescan(self, camera_indices=range(16)):
        with all_controller_command_guard():
            with self._transition_lock:
                self._ensure_not_moving()
                self._release_selected_handles()
                self.camera_candidates = scan_cameras(camera_indices, self._camera_factory)
                self.ports = serial_metadata(self._ports_enumerator)
                return {"cameras": list(self.camera_candidates), "ports": list(self.ports)}

    def close(self, force=False, *, arm_id=None):
        """Release owned handles; force is an explicit last-resort ownership override."""
        guard = all_controller_command_guard() if arm_id is None else controller_command_guard(arm_id)
        with guard:
            with self._transition_lock:
                self._release_selected_handles(force=force, arm_ids=ARM_IDS if arm_id is None else (arm_id,))

    def _ensure_not_moving(self):
        if self._motion_active():
            raise RuntimeError("cannot rescan while motion is active")

    def _release_selected_handles(self, force=False, *, arm_ids=ARM_IDS):
        self._release_stream_cameras(force=force)
        try:
            self._release_camera(force=force)
        finally:
            for arm_id in arm_ids:
                self._close_arm(arm_id, force=force)

    @contextmanager
    def stream_camera(self, index):
        """Share one persistent camera frame cache between local MJPEG subscribers.

        Streaming is read-only.  A handle is opened after the latest scan
        reported that index as usable, stays exclusively owned by this manager,
        and is released only on rescan, explicit close, or app shutdown.
        """
        with self._transition_lock:
            if index not in self.camera_candidates:
                raise ValueError("Camera was not discovered during the latest rescan.")
            entry = self._stream_cameras.get(index)
            if entry is None:
                entry = self._open_persistent_camera(index)
            entry.subscribers += 1
        try:
            yield entry
        finally:
            with self._transition_lock:
                if self._stream_cameras.get(index) is entry:
                    entry.subscribers = max(0, entry.subscribers - 1)
                    if entry.subscribers == 0:
                        self._release_stream_camera(index)

    def read_stream_frame(self, index, camera):
        """Read one frame only while the stream camera remains owned."""
        with self._transition_lock:
            entry = self._stream_cameras.get(index)
            if entry is None or entry is not camera:
                return False, None
            entry._read_once()
            return entry.read_latest()

    def read_stream_sample(self, index, camera):
        """Return the frame and its actual capture timestamp for velocity estimation."""
        with self._transition_lock:
            entry = self._stream_cameras.get(index)
            if entry is None or entry is not camera:
                return False, None, 0.0, 0
            entry._read_once()
            return entry.read_latest_sample()

    def peek_stream_sample(self, index, *, device_id):
        """Read a cached frame safely even while the scan indices are changing."""
        with self._transition_lock:
            entry = self._stream_cameras.get(index)
            path = getattr(entry.camera, "device_path", None) if entry is not None else None
            if not isinstance(path, str) or not path.strip() or camera_device_id(path) != device_id:
                return False, None, 0.0, 0
            return entry.read_latest_sample()

    def freeze_camera_frame(self, index):
        """Read one frame, reusing an active MJPEG handle when it has not closed yet."""
        with self._transition_lock:
            if index not in self.camera_candidates:
                raise ValueError("Camera was not discovered during the latest rescan.")
            entry = self._stream_cameras.get(index)
            if entry is not None:
                return entry.read_latest()
            with self.stream_camera(index) as camera:
                return camera.read_latest()

    def _release_camera(self, force=False):
        camera, index = self.camera, self._camera_index
        if camera is not None:
            try:
                camera.release()
            except Exception:
                self.faulted = True
                if not force:
                    raise
            self.camera = None
            self._camera_index = None
            self._release_claim(_camera_owners, index)
        self._clear_fault_if_released()

    def _release_stream_cameras(self, force=False):
        self._stop_camera_capture_loop()
        for index in list(self._stream_cameras):
            self._release_stream_camera(index, force=force)

    def _release_stream_camera(self, index, force=False):
        entry = self._stream_cameras.get(index)
        if entry is None:
            return
        try:
            entry.release()
        except Exception:
            self.faulted = True
            if not force:
                raise
        del self._stream_cameras[index]
        self._release_claim(_camera_owners, index)
        self._clear_fault_if_released()

    def _open_persistent_cameras(self, indexes):
        pending = []
        try:
            for index in indexes:
                if index in self._stream_cameras:
                    continue
                self._claim(_camera_owners, index, "camera")
                camera = self._camera_factory(index)
                if not camera.isOpened():
                    camera.release()
                    self._release_claim(_camera_owners, index)
                    continue
                pending.append((index, camera))
            for index, camera in pending:
                entry = _PersistentCameraEntry(index, camera, autostart=False)
                self._stream_cameras[index] = entry
            for entry in self._stream_cameras.values():
                entry._read_once()
            self._start_camera_capture_loop()
        except Exception:
            for index, camera in pending:
                if index not in self._stream_cameras:
                    try:
                        camera.release()
                    finally:
                        self._release_claim(_camera_owners, index)
            raise

    def _open_persistent_camera(self, index):
        entry = self._stream_cameras.get(index)
        if entry is not None:
            return entry
        self._claim(_camera_owners, index, "camera")
        camera = None
        try:
            camera = self._camera_factory(index)
            if not camera.isOpened():
                raise ValueError("camera is not open")
            entry = _PersistentCameraEntry(index, camera, autostart=False)
            self._stream_cameras[index] = entry
            entry._read_startup_frame(self._camera_startup_reads, self._camera_startup_interval_seconds)
            return entry
        except Exception:
            if camera is not None:
                try:
                    camera.release()
                except Exception:
                    self.faulted = True
                    raise
            self._release_claim(_camera_owners, index)
            raise

    def _start_camera_capture_loop(self):
        if not self._stream_cameras:
            return
        if self._camera_loop_thread is not None and self._camera_loop_thread.is_alive():
            return
        self._camera_loop_stop = Event()
        self._camera_loop_thread = Thread(target=self._capture_all_cameras_loop, daemon=True, name="persistent-camera-loop")
        self._camera_loop_thread.start()

    def _stop_camera_capture_loop(self):
        if self._camera_loop_thread is None:
            return
        self._camera_loop_stop.set()
        self._camera_loop_thread.join(timeout=2)
        self._camera_loop_thread = None

    def _capture_all_cameras_loop(self):
        while not self._camera_loop_stop.is_set():
            with self._transition_lock:
                entries = list(self._stream_cameras.values())
            for entry in entries:
                if self._camera_loop_stop.is_set():
                    break
                entry._read_once()
            time.sleep(0.03)

    def _close_arm(self, arm_id, force=False):
        arm, identity = self.arms.get(arm_id), self._arm_identities.get(arm_id)
        if arm is not None:
            try:
                close = getattr(arm, "close", None)
                disconnect = getattr(arm, "disconnect", None)
                teardown = disconnect if disconnect is not None else close
                if teardown is not None:
                    teardown()
            except Exception:
                self.faulted = True
                if not force:
                    raise
            self.arms.pop(arm_id, None)
            self._arm_identities.pop(arm_id, None)
            self._release_claim(_arm_owners, identity, owner=self._arm_claim_owner[arm_id])
        self._clear_fault_if_released()

    def _clear_fault_if_released(self):
        if self.camera is None and not self.arms:
            self.faulted = False

    def _claim(self, registry, identity, kind, *, owner=None):
        owner = self if owner is None else owner
        with _ownership_lock:
            current = registry.get(identity)
            if current is not None and current is not owner:
                raise HardwareBusyError(f"{kind} is already owned")
            registry[identity] = owner

    def _release_claim(self, registry, identity, *, owner=None):
        owner = self if owner is None else owner
        with _ownership_lock:
            if registry.get(identity) is owner:
                del registry[identity]


def _ownership_key(identity):
    if isinstance(identity, str):
        normalized = identity.strip().lower()
        if normalized.startswith("\\\\.\\"):
            normalized = normalized[4:]
        return normalized
    try:
        hash(identity)
    except TypeError:
        return id(identity)
    return identity


def _claim_scan_camera(index, scan_owner):
    with _ownership_lock:
        if index in _camera_owners:
            return False
        _camera_owners[index] = scan_owner
        return True


def _release_claim_for_owner(registry, identity, owner):
    with _ownership_lock:
        if registry.get(identity) is owner:
            del registry[identity]
