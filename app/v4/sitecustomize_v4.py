"""裝到每個 V4 Python 環境的 site-packages\sitecustomize.py。找不到擋牆就直接結束，不讓程式在沒有保護下跑。"""
import os
import sys


def _start():
    folder = os.path.abspath(sys.prefix)
    for _ in range(6):
        guard = os.path.join(folder, "v4", "guard.py")
        if os.path.isfile(guard):
            sys.dont_write_bytecode = True
            import importlib.util
            spec = importlib.util.spec_from_file_location("v4_guard", guard)
            module = importlib.util.module_from_spec(spec)
            sys.modules["v4_guard"] = module
            spec.loader.exec_module(module)
            module.install()
            return True
        folder = os.path.dirname(folder)
    return False


try:
    _ok = _start()
except BaseException as error:  # noqa: BLE001 - 任何問題都不能讓程式在沒有保護下繼續
    sys.stderr.write(f"V4 擋牆載入失敗：{error}\n")
    _ok = False
if not _ok:
    sys.stderr.write("V4 擋牆沒有載入，已停止。\n")
    sys.stderr.flush()
    os._exit(97)
