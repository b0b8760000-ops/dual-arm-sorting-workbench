"""擋牆：沒有明確指定用真設備時，任何程式都打不開真的序列埠與攝影機。

每個 V4 的 Python 環境一啟動就先載入這裡（site-packages\\sitecustomize.py），子程序也一樣。
只有環境變數 V4_DEVICES 剛好等於 "real" 才放行；沒設、拼錯、空白都算模擬。

擋在四個地方，由低到高：
  1. serial.win32.CreateFile、serial.Serial.open   真正去開 COM 埠的那一步
  2. cv2.VideoCapture                               數字、裝置名稱一律擋；只准讀影片檔
  3. serial.tools.list_ports*                       不掃描真的埠
  4. Python 的稽核掛鉤                               直接開 COM 路徑、叫別的程式去開鏡頭或手臂
"""

import importlib.abc
import importlib.util
import os
import re
import sys

BLOCKED = "模擬模式：不能打開真的設備"
_COM = re.compile(r"^(\\\\[.?]\\|//[.?]/)?com\d+:?$", re.I)
_OUTSIDE = re.compile(r"dshow|wlkata|mirobot studio|windowscamera|obs64", re.I)
_installed = False
attempts = []  # 擋下來的紀錄，給測試與畫面看


class RealDeviceBlocked(RuntimeError):
    """模擬模式下有程式想打開真設備。"""


def real():
    return os.environ.get("V4_DEVICES") == "real"


def deny(what):
    attempts.append(str(what))
    raise RealDeviceBlocked(f"{BLOCKED}（{what}）")


def _patch_win32(module):
    module.CreateFile = lambda name=None, *_a, **_k: deny(f"序列埠 {name}")


def _patch_serial(module):
    def blocked_open(self, *_a, **_k):
        deny(f"序列埠 {getattr(self, '_port', None) or getattr(self, 'portstr', None)}")

    for name in ("Serial",):
        cls = getattr(module, name, None)
        if cls is not None:
            cls.open = blocked_open


def _patch_ports(module):
    def blocked(*_a, **_k):
        deny("掃描序列埠")

    for name in ("comports", "iterate_comports", "grep"):
        if hasattr(module, name):
            setattr(module, name, blocked)


def _is_file(source):
    return isinstance(source, (str, os.PathLike)) and os.path.isfile(source) and not _COM.match(str(source))


def _patch_cv2(module):
    original = getattr(module, "VideoCapture", None)
    if original is None or getattr(original, "v4_guarded", False):
        return

    def check(args, kwargs):
        source = args[0] if args else kwargs.get("filename", kwargs.get("index"))
        if not _is_file(source):
            deny(f"攝影機 {source}")

    class VideoCapture:
        """包一層，不繼承：OpenCV 的物件沒初始化就丟掉會讓程式當掉。"""

        v4_guarded = True

        def __init__(self, *args, **kwargs):
            if args or kwargs:
                check(args, kwargs)
            self._inner = original(*args, **kwargs)

        def open(self, *args, **kwargs):
            check(args, kwargs)
            return self._inner.open(*args, **kwargs)

        def __getattr__(self, name):
            if name == "_inner":
                raise AttributeError(name)
            return getattr(self._inner, name)

    module.VideoCapture = VideoCapture


PATCHES = {
    "serial.win32": _patch_win32,
    "serial.serialwin32": _patch_serial,
    "serial": _patch_serial,
    "serial.tools.list_ports_windows": _patch_ports,
    "serial.tools.list_ports": _patch_ports,
    "cv2": _patch_cv2,
}


class _Loader(importlib.abc.Loader):
    def __init__(self, inner, patch):
        self.inner, self.patch = inner, patch

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        self.patch(sys.modules.get(module.__name__, module))
        self.patch(module)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self):
        self.busy = set()

    def find_spec(self, name, path=None, target=None):
        patch = PATCHES.get(name)
        if patch is None or name in self.busy:
            return None
        self.busy.add(name)
        try:
            for finder in sys.meta_path:
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(name, path, target)
                if spec is not None:
                    break
            else:
                return None
        finally:
            self.busy.discard(name)
        if spec.loader is not None:
            spec.loader = _Loader(spec.loader, patch)
        return spec


def _audit(event, args):
    if event in ("open", "_winapi.CreateFile", "os.open"):
        name = args[0] if args else None
        if isinstance(name, bytes):
            name = os.fsdecode(name)
        if isinstance(name, str) and _COM.match(name.strip()):
            deny(f"序列埠 {name}")
    elif event == "subprocess.Popen":
        command = args[1] if isinstance(args[1], str) else subprocess_line(args[1])
        first = re.match(r'\s*(?:"([^"]*)"|(\S+))', command)
        program = str(args[0] or (first and (first[1] or first[2])) or "")
        base = os.path.basename(program).lower()
        if _OUTSIDE.search(base) or re.search(r"dshow|video=", command, re.I):
            deny(f"外部程式 {base}")
        if re.match(r"py(thon)?w?[\d.]*(\.exe)?$", base) and (not _own_python(program) or re.search(r"\s-[A-Za-z]*S", command[:command.find(" -c ")] if " -c " in command else command)):
            deny("沒有擋牆的 Python")


def subprocess_line(command):
    return " ".join(f'"{one}"' for one in command or [])


def _own_python(path):
    """只准叫同樣裝了擋牆的 Python（V4 自己的三個環境）。"""
    app = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    full = os.path.normcase(os.path.abspath(str(path).strip('"')))
    return full.startswith(app + os.sep) and "venv" in full


def install():
    """重複呼叫沒關係。真設備模式什麼都不做。"""
    global _installed
    if real() or _installed:
        return
    _installed = True
    sys.meta_path.insert(0, _Finder())
    for name, patch in PATCHES.items():  # 已經載入過的也要補
        if name in sys.modules:
            patch(sys.modules[name])
    sys.addaudithook(_audit)
