"""三批檢查後補的測試（2026-12-26）：睡眠過期、磁碟滿、寫到一半斷電、存檔壞掉、缺檔、數字核帳、辨識程序跟著設定換。只用模擬，不碰真設備。約 1 分鐘。"""
import errno
import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [HERE, os.path.dirname(os.path.abspath(__file__))]
import dynamic  # noqa: E402
import geo  # noqa: E402
import store as files  # noqa: E402
from test_rules import Base, progress, row  # noqa: E402

FULL = OSError(errno.ENOSPC, "磁碟滿")


class Late(unittest.TestCase):
    """T1：等待下降時電腦睡著或時間跳掉，醒來不能補做過期的下降。"""

    def worker(self):
        one = object.__new__(dynamic.Worker)
        one.stop_event, one.lead_s, one.late_tol_s = dynamic.Stop(), 1.0, 0.3
        return one

    def test_overdue(self):
        with mock.patch.object(dynamic.arm_picker.ArmWorker, "pick_cycle", return_value="下降了") as down:
            one, item = self.worker(), types.SimpleNamespace(t_arrive=time.time() + 1.0)
            self.assertEqual(one.pick_cycle("L3", "eraser", item=item), "下降了")
            self.assertEqual(down.call_count, 1)
            for gap in (0.6, -30, -3600):  # 差一點、睡半分鐘、睡一小時
                item.t_arrive = time.time() + gap
                with self.assertRaises(dynamic.Skip) as why:
                    one.pick_cycle("L3", "eraser", item=item)
                self.assertEqual(str(why.exception), "too_late")
            item.t_arrive = time.time() + 1.0
            one.stop_event.set()
            with self.assertRaises(dynamic.Skip) as why:
                one.pick_cycle("L3", "eraser", item=item)
            self.assertEqual(str(why.exception), "stopped")
            self.assertEqual(down.call_count, 1, "過期或按了結束，一次都不能再下去")


class Disk(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def store(self):
        return files.Store(self.root, False)

    def test_full_disk_is_not_success(self):
        """T2：第一次沒寫成，重送同一份也要真的寫；重開讀得到最後成功的那份。"""
        store, first, second = self.store(), progress(), {**progress(), "current": "vision"}
        store.save_progress(first)
        with mock.patch.object(files, "write_json", side_effect=FULL):
            for _ in range(2):
                with self.assertRaises(OSError):
                    store.save_progress(second)
        self.assertEqual(self.store().progress["current"], "dynamic")
        store.save_progress(second)
        self.assertEqual(self.store().progress["current"], "vision")

    def test_power_cut_anywhere(self):
        """T3：整組校正寫到第幾個檔斷電都一樣：重開是完整舊的，或完整新的，不會各半。"""
        names = ("groups/new-1/config.json", "groups/new-1/cameras.json", "proof.json")
        old, new = {name: {"v": 1} for name in names}, {name: {"v": 2} for name in names}
        seen = set()
        for at in range(12):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                self.root = Path(folder)
                store = self.store()
                store.save_progress(progress())
                store._commit(old)
                real, count = files.write_json, [0]

                def cut(path, data):
                    count[0] += 1
                    if count[0] > at:
                        raise FULL
                    real(path, data)
                with mock.patch.object(files, "write_json", cut):
                    try:
                        store._commit(new)
                    except OSError:
                        pass
                again = self.store()
                got = {name: files.read_json(again.root / name)["v"] for name in names}
                self.assertEqual(len(set(got.values())), 1, (at, got))
                self.assertFalse((again.root / "pending.json").exists())
                seen.add(got[names[0]])
        self.assertEqual(seen, {1, 2}, "兩種都要真的試到")

    def test_damaged_progress(self):
        """T4：進度壞了先用上一份；兩份都壞或不見了就停住，不當成全新、不蓋掉校正。"""
        store = self.store()
        store.save_progress(progress())
        store.save_progress({**progress(), "current": "vision"})
        path, spare = store.root / "progress.json", store.root / "progress.json.bak"
        path.write_text("{壞", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.store().progress["current"], "dynamic", "用上一份好的")
        self.assertTrue(list(store.root.glob("progress.json.壞掉的-*")), "壞的那份留著")
        kept = store.root / "groups" / "new-1" / "config.json"
        files.write_json(kept, {"量過": 1})
        for damage in (lambda: (path.write_text("{壞", encoding="utf-8"), spare.write_text("", encoding="utf-8")), lambda: (path.unlink(), spare.unlink())):
            damage()
            with self.assertRaises(files.Damaged):
                self.store()
            self.assertEqual(files.read_json(kept), {"量過": 1})

    def test_missing_files_are_named(self):
        """缺網頁、模型、原來的校正：開之前就說缺哪個；真設備的底線不變。"""
        import server
        site = self.root / "dist"
        self.assertEqual([one.name for one in server.lacking(False, self.root, site)], ["index.html"])
        site.mkdir()
        (site / "index.html").write_text("", encoding="utf-8")
        self.assertEqual(server.lacking(True, self.root, site), [])
        with mock.patch.object(files, "CONTROL", self.root / "空的"), mock.patch.object(files, "PICKING", self.root / "空的"):
            self.assertEqual(len(server.lacking(False, self.root, site)), 2)
            self.assertEqual(len(server.lacking(True, self.root, site)), 7)


class Count(unittest.TestCase):
    """T9、T10：瑕疵＝完成＋沒攔到；跑很久只留最近的明細，件數一件都不少。"""

    def test_settle_and_keep(self):
        one = object.__new__(dynamic.Run)
        one.lock, one.started, one.ended = threading.RLock(), time.time(), None
        one.items, one.order, one.numbers, one.total = {}, [], {}, 0
        one.shift, one.belt, one.id, one.lane_arm = 0, 24.9, "r", {lane: arm for lane, (arm, _, _) in geo.LANES.items()}
        one.workers = {arm: None for arm in geo.ARMS}
        one.counts, one.missed = {"ok": 0, "ng": 0, "unknown": 0}, {}
        one.arms = {arm: {"done": 0, "missed": 0} for arm in geo.ARMS}
        one.save, one.gap_of = lambda: None, None
        lanes, now = list(geo.LANES), time.time()
        for k in range(3000):
            status, lane = ("OK", "NG", "UNDECIDED", "NG")[k % 4], lanes[(k // 4) % 4]
            one._seen({"event_id": f"a-{k}", "t": now, "product": "eraser", "lane": lane, "x_mm": 200, "y_mm": 80})
            for _ in range(2):  # 重複送來的不能重算
                one._judged({"event_id": f"a-{k}", "lane": lane, "status": status})
            if k % 4 == 1:
                for _ in range(2):
                    one._result(one.items[f"a-{k}"]["arm"], types.SimpleNamespace(event_id=f"a-{k}"), "picked", "", None)
            elif status == "NG" and k < 2990:
                one._result(one.items[f"a-{k}"]["arm"], types.SimpleNamespace(event_id=f"a-{k}"), "missed", "too_late", None)
        self.assertEqual(one.counts, {"ok": 750, "ng": 1500, "unknown": 750})
        self.assertLessEqual(len(one.items), dynamic.KEEP)
        self.assertEqual(len(one.items), len(one.order))
        total = lambda: sum(part["done"] + part["missed"] for part in one.arms.values())
        self.assertLess(total(), 1500)
        one._settle()
        one._settle()
        self.assertEqual((total(), sum(one.missed.values())), (1500, 750))
        self.assertGreater(one.missed["stopped"], 0)


class Swap(Base):
    def test_other_group_reopens_vision(self):
        """換了校正組、模型或滑道，開著的辨識要關掉重開，不能沿用。"""
        self.s.store.save_progress(progress())
        first = self.s._eye_sign()
        self.assertEqual(self.s._eye_sign(), first)
        lanes = {lane: [y0 + 1, y1 + 1] for lane, (_arm, y0, y1) in geo.LANES.items()}
        self.s.store.save_progress({**progress(camera=row(data={"lanes": lanes})), "group": "new-1"})
        self.assertNotEqual(self.s._eye_sign(), first)
        old = self.s.eye = types.SimpleNamespace(alive=True, stop=lambda: setattr(old, "alive", False))
        self.s.eye_sign = first
        with mock.patch.object(self.s.store, "camera_matrix", return_value=None), self.assertRaises(geo.Refused):
            self.s.open_eye()
        self.assertFalse(old.alive, "上一組的那個要先關掉")


if __name__ == "__main__":
    unittest.main()
