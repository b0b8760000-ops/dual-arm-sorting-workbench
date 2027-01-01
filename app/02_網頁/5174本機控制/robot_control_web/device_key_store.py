"""Remember the Render device key on this computer, encrypted with Windows DPAPI.

The key is encrypted for the current Windows user (CryptProtectData), so the
file is useless on another computer or another account. It lives outside the
project folder (%LOCALAPPDATA%), so copying or zipping the project never takes
it along. The key itself is never sent back to the browser; only whether one is
saved and its last four characters.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

_ENTROPY = b"robot-control-web/render-device-key/v1"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _take(blob: _Blob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


def protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("只有 Windows 能加密儲存金鑰。")
    plain, _keep1 = _blob(data)
    extra, _keep2 = _blob(_ENTROPY)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(plain), None, ctypes.byref(extra),
                                                  None, None, 0x1, ctypes.byref(out)):
        raise OSError("Windows 加密失敗。")
    return _take(out)


def unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("只有 Windows 能讀取加密的金鑰。")
    cipher, _keep1 = _blob(data)
    extra, _keep2 = _blob(_ENTROPY)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(cipher), None, ctypes.byref(extra),
                                                    None, None, 0x1, ctypes.byref(out)):
        raise OSError("無法解開已儲存的金鑰（可能是換了電腦或 Windows 帳號），請重新輸入。")
    return _take(out)


def default_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "RobotControlWeb" / "render_device_key.bin"


class DeviceKeyStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else default_path()

    def save(self, key: str) -> None:
        key = key.strip()
        if not key:
            raise ValueError("金鑰是空的。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_bytes(protect(key.encode("utf-8")))
        temporary.replace(self.path)

    def load(self) -> str:
        if not self.path.exists():
            return ""
        return unprotect(self.path.read_bytes()).decode("utf-8")

    def forget(self) -> bool:
        existed = self.path.exists()
        self.path.unlink(missing_ok=True)
        return existed

    def status(self) -> dict:
        if not self.path.exists():
            return {"saved": False, "ending": None}
        try:
            key = self.load()
        except OSError as error:
            return {"saved": False, "ending": None, "error": str(error)}
        return {"saved": bool(key), "ending": key[-4:] if len(key) >= 8 else None}
