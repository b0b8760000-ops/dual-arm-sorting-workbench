"""Safety-gated controller initialization with bounded controller I/O."""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
import re
from typing import Any, Callable

from right_arm_cartesian_jog import is_idle_state

from .homing_capture import HomingCapture


class InitializationSafetyError(RuntimeError):
    """Raised when an initialization action lacks its required confirmation."""


class InitializationService:
    """Own one arm only after a fresh, bounded, parsed controller status read."""

    STATUS_READ_TIMEOUT_SECONDS = 3.0
    HOME_IDLE_TIMEOUT_SECONDS = 45.0
    STATUS_POLL_INTERVAL_SECONDS = 0.1
    STATUS_FRAME_PATTERN = re.compile(r"<[^<>]*Angle\(ABCDXYZ\):[^<>]*>")

    def __init__(self, arm_factory: Callable[[str], Any], *, release_arm: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 status_reader: Callable[[Any], Any | None] | None = None) -> None:
        self._arm_factory, self._release_arm = arm_factory, release_arm
        self._clock, self._sleep = clock, sleep
        self._status_reader = status_reader
        self._capture: HomingCapture | None = None
        self.telemetry = None
        self._arm: Any | None = None
        self._port: str | None = None
        self._controller_state: Any | None = None
        self._initialized = False
        self._dynamic_session = None
        self._last_status = None

    def connect(self, port: str, confirmed: bool) -> dict[str, Any]:
        """Open a port only after acknowledging the SDK constructor reset side effect."""
        if confirmed is not True:
            raise InitializationSafetyError("Connection requires confirmed: true.")
        port = self._validated_port(port)
        # Reconnecting must not orphan a previously accepted handle if opening
        # the replacement port fails.
        self._fail_closed()
        try:
            self._arm, self._port = self._arm_factory(port), port
            self._read_fresh_status(self.STATUS_READ_TIMEOUT_SECONDS)
        except Exception:
            self._fail_closed()
            raise
        return self.status()

    def reset(self) -> None:
        self._arm = self._port = self._controller_state = None
        self._initialized = False
        self._dynamic_session = None

    def verify_ready(self, port: str) -> bool:
        """Recheck an existing homed connection without reconnecting or moving."""
        if not self._initialized or self._arm is None or self._port != port:
            return False
        try:
            self._read_fresh_status(self.STATUS_READ_TIMEOUT_SECONDS)
            if not self._is_explicit_idle():
                raise InitializationSafetyError("手臂未回報 Idle，請核對狀態後再初始化。")
        except BaseException:
            self._initialized = False
            raise
        return True

    def begin_dynamic_session(self):
        if not self._initialized or self._arm is None or self._dynamic_session is not None:
            raise InitializationSafetyError("手臂尚未完成初始化，無法交給試吸。")
        token = object()
        self._dynamic_session = (token, self._arm, self._port)
        self._initialized = False
        self._controller_state = "Dynamic"
        return token

    def finish_dynamic_session(self, token, successful: bool) -> None:
        session = self._dynamic_session
        self._initialized = False
        self._dynamic_session = None
        if (not successful or session is None or session[0] is not token
                or session[1] is not self._arm or session[2] != self._port):
            self._controller_state = None
            raise InitializationSafetyError("試吸未正常交接，請重新初始化。")
        try:
            connected = getattr(self._arm, "is_connected", False)
            if callable(connected):
                connected = connected()
            if connected is not True:
                raise InitializationSafetyError("手臂連線已中斷，請重新初始化。")
            self._read_fresh_status(self.STATUS_READ_TIMEOUT_SECONDS)
            if not self._is_explicit_idle() or getattr(self._last_status, "pump_pwm", None) != 0:
                raise InitializationSafetyError("尚未確認 Idle 與吸盤關閉，請核對後初始化。")
            self._initialized = True
        except BaseException:
            self._controller_state = None
            raise

    def initialize(self, port: str, confirmed: bool, workspace_clear: bool, *,
                   capture_dir: Path | None = None) -> dict[str, Any]:
        self._require(confirmed, workspace_clear)
        with self._capture_session(capture_dir, "initialize") as capture:
            try:
                self.connect(port, confirmed=True)
                self._send("$X")
                self._home_controller()
            except Exception:
                self._fail_closed()
                raise
        return self.status() | ({"homing_capture": capture.summary} if capture else {})

    def unlock_only(self, confirmed: bool) -> dict[str, Any]:
        if confirmed is not True:
            self._initialized = False
            raise InitializationSafetyError("Unlock requires confirmed: true.")
        try:
            self._initialized = False
            self._send("$X")
            self._read_fresh_status(self.STATUS_READ_TIMEOUT_SECONDS)
        except Exception:
            self._fail_closed()
            raise
        return self.status()

    def home_again(self, confirmed: bool, workspace_clear: bool, *,
                   capture_dir: Path | None = None) -> dict[str, Any]:
        self._require(confirmed, workspace_clear)
        with self._capture_session(capture_dir, "home_again") as capture:
            try:
                self._initialized = False
                self._home_controller()
            except Exception:
                self._fail_closed()
                raise
        return self.status() | ({"homing_capture": capture.summary} if capture else {})

    def _home_controller(self):
        self._send("$H")
        self._wait_for_idle(self.HOME_IDLE_TIMEOUT_SECONDS)
        self._send("M20")
        self._send("G90")
        self._read_fresh_status(self.STATUS_READ_TIMEOUT_SECONDS)
        self._initialized = self._is_explicit_idle()

    @contextmanager
    def _capture_session(self, directory, operation):
        if directory is None:
            yield None
            return
        capture = HomingCapture(directory, operation, self._clock)
        self._capture = capture
        try:
            yield capture
        except Exception as error:
            capture.save("failed", str(error))
            raise
        else:
            capture.save("idle" if self._initialized else "not_idle")
        finally:
            self._capture = None

    def status(self) -> dict[str, Any]:
        return {"port": self._port, "connected": self._arm is not None,
                "controller_state": self._controller_state, "initialized": self._initialized}

    def _require(self, confirmed: bool, workspace_clear: bool) -> None:
        if confirmed is not True:
            self._initialized = False
            raise InitializationSafetyError("Initialization requires confirmed: true.")
        if workspace_clear is not True:
            self._initialized = False
            raise InitializationSafetyError("Initialization requires workspace_clear: true.")

    @staticmethod
    def _validated_port(port: object) -> str:
        if not isinstance(port, str) or not port.strip():
            raise ValueError("port must be a non-empty string")
        return port.strip()

    def _is_explicit_idle(self) -> bool:
        return self._controller_state is not None and is_idle_state(self._controller_state)

    def _send(self, command: str) -> None:
        arm = self._required_arm()
        if self._capture is not None:
            self._capture.command(command)
        if self.telemetry is not None:
            self.telemetry.observe_initialization_command(command)
        arm.send_msg(command, wait_ok=False, wait_idle=False)

    def _read_fresh_status(self, timeout: float) -> Any:
        deadline = self._clock() + timeout
        while True:
            arm = self._required_arm()
            if self._status_reader is None:
                status = self._read_sdk_status_once(arm, self._capture, self.telemetry)
            else:
                status = self._status_reader(arm)
                if self._capture is not None:
                    self._capture.observe(None, status)
                if self.telemetry is not None:
                    self.telemetry.observe_initialization_status(None, status)
            if status is not None:
                self._last_status = status
                self._controller_state = getattr(status, "state", None)
                return self._controller_state
            if self._clock() >= deadline:
                raise RuntimeError("Timed out waiting for a parsed controller status.")
            self._sleep(min(self.STATUS_POLL_INTERVAL_SECONDS, max(0.0, deadline - self._clock())))

    def _wait_for_idle(self, timeout: float) -> None:
        deadline = self._clock() + timeout
        while True:
            self._read_fresh_status(min(self.STATUS_READ_TIMEOUT_SECONDS, max(0.0, deadline - self._clock())))
            if self._is_explicit_idle():
                return
            if self._clock() >= deadline:
                raise RuntimeError("Timed out waiting for controller Idle after homing.")
            self._sleep(min(self.STATUS_POLL_INTERVAL_SECONDS, max(0.0, deadline - self._clock())))

    def _required_arm(self) -> Any:
        if self._arm is None:
            raise RuntimeError("The controller is not connected.")
        return self._arm

    @staticmethod
    def _read_sdk_status_once(arm: Any, capture: HomingCapture | None = None, telemetry=None) -> Any | None:
        raw = arm.send_cmd_get_status(disable_debug=True)
        status = None
        try:
            message = InitializationService._status_parser_input(raw)
            if message is None:
                return None
            try:
                parsed = arm._parse_status(message)
            except SystemExit:
                return None
            if isinstance(parsed, tuple) and len(parsed) == 2 and parsed[0] is True:
                status = parsed[1]
            return status
        finally:
            if capture is not None:
                capture.observe(raw, status)
            if telemetry is not None:
                telemetry.observe_initialization_status(raw, status)

    @staticmethod
    def _status_parser_input(raw: Any) -> Any | None:
        if not isinstance(raw, str):
            return raw
        match = InitializationService.STATUS_FRAME_PATTERN.search(raw)
        if match:
            return match.group(0)
        if any(token in raw for token in ("WLKATA Robot started", "Info,", "ok", "$H", "$X")):
            return None
        return raw

    def _fail_closed(self) -> None:
        try:
            if self._arm is not None:
                if self._release_arm is not None:
                    self._release_arm()
                else:
                    close = getattr(self._arm, "close", None) or getattr(self._arm, "disconnect", None)
                    if callable(close):
                        close()
        finally:
            self.reset()
