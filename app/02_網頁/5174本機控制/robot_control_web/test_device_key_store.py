import sys
import tempfile
import time
import unittest
from pathlib import Path

from robot_control_web.device_key_store import DeviceKeyStore
from robot_control_web.test_dynamic_pick_runner import FAKE

TEST_KEY = "test-key-not-real-0000-abcd"


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
class DeviceKeyStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = DeviceKeyStore(Path(self.tmp.name) / "key.bin")

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_is_encrypted_and_forgettable(self):
        self.assertEqual(self.store.status(), {"saved": False, "ending": None})
        self.store.save(f"  {TEST_KEY} ")
        self.assertNotIn(TEST_KEY.encode(), self.store.path.read_bytes())   # 檔案裡不是明文
        self.assertEqual(self.store.load(), TEST_KEY)
        self.assertEqual(self.store.status(), {"saved": True, "ending": "abcd"})
        self.assertTrue(self.store.forget())
        self.assertEqual(self.store.load(), "")

    def test_broken_file_reports_instead_of_crashing(self):
        self.store.path.write_bytes(b"not encrypted")
        self.assertFalse(self.store.status()["saved"])
        self.assertIn("error", self.store.status())


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
class DeviceKeyApiTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from robot_control_web.app import create_app
        from robot_control_web.test_overhead_api import FakeCameraCatalog, FakeMotion, FakeStore, SampleCamera
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        project = base / "02_網頁" / "5174本機控制"
        project.mkdir(parents=True)
        folder = base / "08_動態吸取"
        folder.mkdir()
        (folder / "config.json").write_text('{"arms": {"right": {}}, "belt": {"speed_mm_s": 24}, "timing": {"lead_time_s": 1, "lateral_move_s": 3}}',
                                            encoding="utf-8")
        for name in ("vision_trigger.py", "arm_picker.py"):
            (folder / name).write_text(FAKE, encoding="utf-8")
        self.keys = DeviceKeyStore(base / "key.bin")
        self.client = TestClient(create_app(store=FakeStore(self.tmp.name), hardware=SampleCamera(), motion=FakeMotion(),
                                            camera_catalog=FakeCameraCatalog(), project_root=project,
                                            device_key_store=self.keys))

    def tearDown(self):
        self.client.post("/api/dynamic-run/stop", json={})
        self.tmp.cleanup()

    def arm_log(self, text, timeout=10, times=1):
        deadline = time.time() + timeout
        while time.time() < deadline:
            log = "\n".join(row["text"] for row in self.client.get("/api/dynamic-run").json()["arm"]["lines"])
            if log.count(text) >= times:
                return log
            time.sleep(0.1)
        self.fail(log)

    def start_live(self, **extra):
        return self.client.post("/api/dynamic-run/start", json={"mode": "live", "confirmed": True, "upload": True, **extra})

    def test_remember_then_reuse_with_empty_field_then_forget(self):
        response = self.start_live(api_key=TEST_KEY, remember_key=True)
        self.assertEqual(201, response.status_code, response.text)
        self.assertEqual(response.json()["device_key"], {"saved": True, "ending": "abcd"})
        self.assertNotIn(TEST_KEY, response.text)                        # 金鑰不會回傳給網頁
        self.arm_log("KEY yes")
        self.client.post("/api/dynamic-run/stop", json={})

        response = self.start_live(api_key="")                           # 留空 = 用已儲存的
        self.assertEqual(201, response.status_code, response.text)
        second_run = self.arm_log("KEY", times=2).split("=== 開始")[-1]
        self.assertIn("KEY yes", second_run)
        self.client.post("/api/dynamic-run/stop", json={})

        self.assertTrue(self.client.post("/api/dynamic-run/device-key/forget", json={}).json()["forgotten"])
        refused = self.start_live(api_key="")                             # 沒存也沒填：拒絕
        self.assertEqual(422, refused.status_code)
        self.assertIn("金鑰", refused.json()["detail"])

    def test_not_remembered_unless_asked(self):
        self.assertEqual(201, self.start_live(api_key=TEST_KEY).status_code)
        self.assertFalse(self.keys.status()["saved"])


if __name__ == "__main__":
    unittest.main()
