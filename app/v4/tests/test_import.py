"""匯入模型：檢查三類、同名、重複、壞檔、不是 .pt、還沒連線、舊頁。用真的辨識模型。"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import server  # noqa: E402
import store as files  # noqa: E402
from service import Service, model_name  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402


class Import(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="v4-test-", ignore_cleanup_errors=True)
        self.addCleanup(self.folder.cleanup)
        self.s = Service(self.folder.name)
        self.addCleanup(self.s.close)
        self.web = TestClient(server.make_app(self.s, 5199), base_url="http://127.0.0.1:5199")
        self.usual = (files.PICKING / "best (9).pt").read_bytes()

    def send(self, name, data, headers=None, page=""):
        return self.web.post("/api/v4/models", params={"name": name, "page": page}, content=data, headers={"x-v4": "1"} if headers is None else headers)

    def code(self, *args, **more):
        got = self.send(*args, **more).json()
        self.assertFalse(got["ok"], got)
        return got["failures"][0]["code"]

    def left(self):
        return sorted(one.name for one in (self.s.store.root / "models").rglob("*.pt"))

    def test_names(self):
        self.assertEqual([model_name(one) for one in ("我的 模型.pt", r"..\..\a:b.PT", "../../x.pt", ".pt", "CON.pt", "a" * 90 + ".pt")], ["我的 模型", "ab", "x", "模型", "模型 CON", "a" * 60])

    def test_twice(self):
        """第一次打開時，兩處同時要清單。"""
        got, start = [], threading.Barrier(4)
        def one():
            start.wait()
            got.append(self.s.call("listModels", {}))
        crowd = [threading.Thread(target=one) for _ in range(4)]
        [each.start() for each in crowd], [each.join() for each in crowd]
        self.assertTrue(all(each["ok"] and len(each["models"]) == len(got[0]["models"]) > 0 for each in got), got)

    def test_import(self):
        self.assertEqual(self.code("a.pt", self.usual), "not-ready", "還沒連線不收")
        self.s.put(claimed=True)
        self.assertEqual(self.send("a.pt", self.usual, headers={}).status_code, 403, "別的網站不能送")
        self.assertEqual([self.code("a.txt", b"x"), self.code("a.pt", b""), self.code("a.pt", b"not a model" * 50)], ["model-file", "model-file", "model-broken"])
        self.assertEqual(self.left(), [], "沒過的不留")
        got = self.send("again.pt", self.usual).json()
        self.assertEqual((got["ok"], got["id"], got["had"]), (True, "best (9)", True), "本來就有的不重複存")
        self.assertEqual(self.left(), [])
        before = len(self.s.list_models()["models"])
        extra = self.usual + b"\0" * 8  # 內容不同、名字相同
        rename = lambda names: setattr(self.s.detector, "ask", lambda *a, **k: {"ok": True, "task": "detect", "names": names})
        real = self.s.detector.ask
        rename(["correction-tape", "eraser"])
        self.assertEqual(self.code("short.pt", extra), "model-short")
        rename(["tape", "eraser", "defect"])
        self.assertEqual(self.code("short.pt", extra), "model-short", "名稱要和運轉程式用的一樣")
        self.s.detector.ask = lambda *a, **k: {"ok": True, "task": "classify", "names": ["correction-tape", "eraser", "defect"]}
        self.assertEqual(self.code("kind.pt", extra), "model-kind")
        rename(["correction-tape", "eraser", "defect"])
        got = self.send("BEST (9).pt", extra).json()
        self.assertEqual((got["id"], got["had"]), ("BEST (9)-2", False), "同名的另外取名，不蓋掉原來的")
        self.assertEqual(self.left(), ["BEST (9)-2.pt"])
        self.s.detector.ask = real
        self.assertEqual(len(self.s.list_models()["models"]), before + 1)
        self.assertTrue(self.s.call("useModel", {"id": "best (9)"})["ok"], "原來的還能用")
        self.assertEqual(self.s.call("addModel", {"name": "a", "part": "C:/x"})["failures"][0]["code"], "unknown", "不能從一般指令指定路徑")
        self.s.run = object()
        try:
            self.assertEqual(self.code("a.pt", self.usual), "dynamic")
        finally:
            self.s.run = None
        self.s.take_page("now")
        self.assertEqual(self.code("a.pt", self.usual, page="old"), "old-page")


if __name__ == "__main__":
    unittest.main()
