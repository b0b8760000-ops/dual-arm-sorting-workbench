"""模擬模式打不開真設備。每一項都在乾淨的子程序裡試，跟平常啟動一樣。"""
import os
import subprocess
import sys
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(APP, ".venv-web", "Scripts", "python.exe")
VISION = os.path.join(APP, ".venv-vision", "Scripts", "python.exe")
CHECK = os.path.join(APP, "02_網頁", "5174本機控制", ".vision-venv", "Scripts", "python.exe")


def run(python, code, **extra):
    env = {key: value for key, value in os.environ.items() if key != "V4_DEVICES"}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", **extra)
    body = textwrap.dedent("""
        import sys, v4_guard
        def blocked(call):
            try:
                call()
            except BaseException as error:
                # 廠商的程式會把錯誤改成 SystemExit，所以也看擋牆自己的紀錄
                assert type(error).__name__ == 'RealDeviceBlocked' or v4_guard.attempts, repr(error)
                v4_guard.attempts.clear()
                return
            raise SystemExit('沒有擋住')
    """) + textwrap.dedent(code) + "\nprint('OK')\n"
    done = subprocess.run([python, "-"], input=body, capture_output=True, text=True, encoding="utf-8", env=env, timeout=180)
    return done


class Guard(unittest.TestCase):
    def ok(self, python, code, **extra):
        done = run(python, code, **extra)
        self.assertEqual((done.returncode, done.stdout.strip().splitlines()[-1:]), (0, ["OK"]), done.stderr[-1500:])

    def test_serial(self):
        self.ok(WEB, """
            import serial, serial.win32
            for port in ('COM3', 'COM5', '//./COM3', r'\\\\.\\COM11'):
                blocked(lambda: serial.Serial(port))
                blocked(lambda: serial.win32.CreateFile(port, 0, 0, None, 3, 0, None))
            one = serial.Serial(); one.port = 'COM3'
            blocked(one.open)
            blocked(lambda: serial.serial_for_url('COM3'))
        """)

    def test_scan(self):
        self.ok(WEB, """
            from serial.tools import list_ports, list_ports_windows
            blocked(lambda: list(list_ports.comports()))
            blocked(lambda: list(list_ports_windows.comports()))
        """)

    def test_sdk(self):
        self.ok(WEB, """
            import wlkata_mirobot
            blocked(lambda: wlkata_mirobot.WlkataMirobot(portname='COM3'))
            blocked(lambda: wlkata_mirobot.WlkataMirobot(portname='COM5'))
        """)

    def test_raw_open(self):
        self.ok(WEB, """
            import os
            blocked(lambda: open('COM3', 'wb'))
            blocked(lambda: open(r'\\\\.\\COM5', 'r+b', buffering=0))
            blocked(lambda: os.open('COM3', os.O_RDWR))
        """)

    def test_other_programs(self):
        base = os.path.join(sys.base_prefix, "python.exe")
        self.ok(WEB, f"""
            import subprocess
            blocked(lambda: subprocess.Popen(['ffmpeg', '-f', 'dshow', '-i', 'video=GENERAL WEBCAM']))
            blocked(lambda: subprocess.Popen('ffmpeg -f dshow -list_devices true -i dummy'))
            blocked(lambda: subprocess.Popen([{base!r}, '-c', 'pass']))
            blocked(lambda: subprocess.Popen([sys.executable, '-S', '-c', 'pass']))
            assert subprocess.run([sys.executable, '-c', 'pass']).returncode == 0
        """)

    def camera(self, python):
        self.ok(python, """
            import cv2, os
            for source in (0, 1, 3, 'video=GENERAL WEBCAM', '@device_pnp_x'):
                blocked(lambda: cv2.VideoCapture(source))
            blocked(lambda: cv2.VideoCapture(3, cv2.CAP_DSHOW))
            blocked(lambda: cv2.VideoCapture().open(0))
            from cv2 import VideoCapture
            blocked(lambda: VideoCapture(0))
        """)

    def test_camera_web(self):
        self.camera(WEB)

    def test_camera_vision(self):
        self.camera(VISION)

    def test_camera_check(self):
        self.camera(CHECK)

    def test_only_exact_word_opens(self):
        """設定拼錯、留白、大小寫不同都當模擬。"""
        for value in ("", "REAL", "true", "1", "real ", "sim"):
            self.ok(WEB, "import serial\nblocked(lambda: serial.Serial('COM3'))", V4_DEVICES=value)

    def test_real_mode_is_not_patched(self):
        """真設備模式只看有沒有換掉函式，不去開任何東西。"""
        self.ok(WEB, """
            import v4_guard, serial, serial.win32
            assert v4_guard.real()
            assert serial.Serial.open.__module__ == 'serial.serialwin32'
        """, V4_DEVICES="real")


if __name__ == "__main__":
    unittest.main(verbosity=2)
