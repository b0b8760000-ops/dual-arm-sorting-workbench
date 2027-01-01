import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from robot_control_web.dynamic_pick_runner import DynamicPickRunner, count_lines, presentation

FAKE = r'''
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
stop = Path(args[args.index("--stop-file") + 1])
print("ARGS", " ".join(a for a in args if a != str(stop)))
print("KEY", "yes" if os.environ.get("DEVICE_API_KEY") else "no")
print("[完成] eraser NG 道=L3 ID=1")
print("[right] L3 eraser → picked ")
print("[right] L4 eraser → missed too_late")
while not stop.exists():
    time.sleep(0.05)
print("收到網頁停止指令，停止中…")
'''


class DynamicPickRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        for name in ("vision_trigger.py", "arm_picker.py"):
            (self.folder / name).write_text(FAKE, encoding="utf-8")
        (self.folder / "config.json").write_text('{"arms": {"right": {}}}', encoding="utf-8")
        self.runner = DynamicPickRunner(self.folder, python=lambda: sys.executable)

    def tearDown(self):
        self.runner.stop()
        self.tmp.cleanup()

    def wait_for(self, proc, text, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            joined = "\n".join(row["text"] for row in proc.status()["lines"])
            if text in joined:
                return joined
            time.sleep(0.05)
        self.fail(f"沒有看到 {text!r}：\n{joined}")

    def test_retained_vision_uses_fixed_belt_with_display_model(self):
        self.runner.arm.fixed_belt_prediction = True
        settings = {"vision":{"model_path":"selected.pt"},"timing":{"lead_time_s":2,"use_item_speed":True}}
        self.runner.start("dry", upload=False, presentation_config=settings)
        self.wait_for(self.runner.vision,"ARGS --no-upload --config")
        used = json.loads((Path(self.runner._preview_directory.name)/"config.json").read_text(encoding="utf-8"))
        self.assertFalse(used["timing"]["use_item_speed"])
        self.assertEqual(used["vision"]["model_path"],"selected.pt")
        self.assertEqual(used["timing"]["lead_time_s"],2)
        self.assertTrue(settings["timing"]["use_item_speed"])

    def test_paired_run_keeps_left_single_item_settings(self):
        from types import SimpleNamespace
        original={"arms":{"left":{"follow_belt":True,"continuous_path":False},
                          "right":{"follow_belt":True}},"timing":{"lead_time_s":2}}
        path=self.folder/"config.json"
        path.write_text(json.dumps(original),encoding="utf-8")
        paired=json.loads(json.dumps(original))
        paired["arms"]["right"]={"follow_belt":False,"pick_x_mm":750}
        self.runner.pair_run=SimpleNamespace(config=paired)
        self.runner.start("dry",upload=False,skip_box=False,
            plan=(("left","right"),{"L1":"left","L2":"left","L3":"right","L4":"right"}),
            presentation_config=paired)
        log=self.wait_for(self.runner.arm,"ARGS")
        self.assertIn("--arm both",log)
        self.assertFalse(paired["arms"]["left"]["follow_belt"])
        self.assertEqual(paired["arms"]["right"],{"follow_belt":False,"pick_x_mm":750})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),original)

    def test_check_mode_starts_only_the_camera(self):
        self.runner.start("check", upload=False)
        self.wait_for(self.runner.vision, "ARGS --no-upload")
        self.assertFalse(self.runner.arm.running())

    def test_dry_run_passes_web_confirmation_home_and_no_upload(self):
        self.runner.start("dry", upload=True, api_key="secret")  # upload is ignored outside live
        log = self.wait_for(self.runner.arm, "KEY no")
        self.assertIn("--mode dry --arm right --yes --home --skip-box --no-upload", log)
        self.assertIn("KEY no", log)
        self.assertTrue(self.runner.busy())

    def test_stop_uses_the_stop_file_so_programs_clean_up(self):
        self.runner.start("dry", upload=False)
        self.wait_for(self.runner.arm, "ARGS")
        self.assertEqual(self.runner.stop(), {"arm": True, "vision": True})
        self.assertFalse(self.runner.busy())
        self.assertIn("收到網頁停止指令", "\n".join(r["text"] for r in self.runner.arm.status()["lines"]))
        self.assertFalse(self.runner.arm.stop_file.exists())

    def test_live_upload_needs_key_and_passes_it_only_through_environment(self):
        with self.assertRaises(ValueError):
            self.runner.start("live", upload=True, api_key=" ")
        self.assertFalse(self.runner.busy())
        self.runner.start("live", upload=True, api_key="secret")
        log = self.wait_for(self.runner.arm, "KEY")
        self.assertIn("KEY yes", log)
        self.assertNotIn("secret", log)
        self.assertNotIn("--no-upload", log)

    def test_cannot_start_twice(self):
        self.runner.start("check", upload=False)
        with self.assertRaises(RuntimeError):
            self.runner.start("dry", upload=False)

    def test_status_counts_and_incremental_lines(self):
        self.runner.start("dry", upload=False)
        self.wait_for(self.runner.arm, "missed")
        status = self.runner.status()
        self.assertEqual(status["arm"]["counts"]["picked"], 1)
        self.assertEqual(status["arm"]["counts"]["missed_reasons"], {"too_late": 1})
        last = status["arm"]["last_seq"]
        self.assertEqual(self.runner.status(since_arm=last)["arm"]["lines"], [])

    def test_clear_view_only_hides_earlier_lines(self):
        self.runner.start("dry", upload=False)
        self.wait_for(self.runner.arm, "missed")
        self.assertEqual(self.runner.show()["arm_counts"]["picked"], 1)
        self.runner.clear_view()
        show = self.runner.show()
        self.assertEqual((show["arm_counts"]["picked"], show["events"]), (0, []))
        self.assertTrue(self.runner.busy())                                   # 程式照常執行
        self.assertEqual(self.runner.status()["arm"]["counts"]["picked"], 1)  # 12 頁不受影響

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.runner.start("fast", upload=False)

    def test_count_lines_undecided_relink_and_timing(self):
        counts = count_lines([
            "[接回] 追蹤編號 2 是同一件 eraser（原 ID=1）",
            "[完成] eraser 未判定 道=L3 ID=1 完整畫面=3/40 瑕疵畫面=0",
            "[right] L3 eraser → picked  觸發晚=3.0ms 下降=0.6s 一圈=5.4s 換道=0.0s",
            "[right] L4 eraser → picked  觸發晚=5.0ms 下降=0.8s 一圈=6.0s 換道=1.1s",
        ])
        self.assertEqual((counts["undecided"], counts["relinked"], counts["picked"]), (1, 1, 2))
        self.assertEqual(counts["items"][0], {"product": "eraser", "status": "未判定", "lane": "L3", "track_id": "1",
                                              "complete": 3, "frames": 40, "defect": 0, "defect_conf": None})
        with_conf = count_lines(["[完成] eraser OK 道=L3 ID=2 完整畫面=60/80 瑕疵畫面=1 最高瑕疵信心=0.18"])
        self.assertEqual(with_conf["items"][0]["defect_conf"], 0.18)
        self.assertEqual(counts["timing"]["descend_s"]["median"], 0.7)
        self.assertEqual(counts["timing"]["cycle_s"]["max"], 6.0)
        self.assertEqual(counts["timing"]["lane_change_s"]["count"], 1)

    def test_presentation_joins_camera_verdict_and_arm_result(self):
        row = lambda t, text: {"t": t, "text": text}
        vision = [row(1, "[完成] eraser OK 道=L3 ID=4 完整畫面=60/80 瑕疵畫面=0"),
                  row(2, "[完成] correction-tape NG 道=L4 ID=7 完整畫面=20/120 瑕疵畫面=20")]
        arm = [row(2.1, "[right] 狀態=排定吸取 ID=7"),
               row(2.2, "[right] 狀態=下降吸取 ID=7")]
        show = presentation(vision, arm, "live")
        self.assertEqual(show["step"], 3)
        self.assertEqual(show["lanes"]["L4"]["status"], "NG")
        arm.append(row(9, "[right] L4 correction-tape → picked  觸發晚=3.0ms 下降=1.0s 一圈=20.0s 換道=2.6s 對準偏移=+1.0mm ID=7"))
        arm.append(row(9.1, "[right] 狀態=等待中"))
        show = presentation(vision, arm, "live")
        self.assertEqual(show["events"][0]["arm"], "picked")        # 最新在最前面
        self.assertEqual(show["events"][1]["arm"], None)            # OK 品手臂不動
        self.assertEqual(show["boxes"], {"correction-tape": 1})
        self.assertEqual(show["step"], 1)
        self.assertEqual(presentation(vision, arm, "dry")["boxes"], {})   # 空跑不算進收集盒

    def test_presentation_keeps_late_ng_separate_from_a_matching_short_ok_id(self):
        vision = [{"t": 1, "text": "[完成] eraser OK 道=L3 ID=7 完整畫面=20/25 瑕疵畫面=0"}]
        arm = [{"t": 2, "text": "[right] L3 eraser → missed too_late ID=7"}]
        show = presentation(vision, arm, "dry")
        self.assertEqual((show["events"][0]["status"], show["events"][0]["reason"]), ("NG", "too_late"))
        self.assertEqual((show["events"][1]["status"], show["events"][1]["arm"]), ("OK", None))

    def test_presentation_matches_a_late_result_by_full_event_id(self):
        vision = [{"t": 1, "text": "[完成] eraser NG 道=L3 ID=7 完整畫面=20/25 瑕疵畫面=10 最高瑕疵信心=0.18 EID=a-7"},
                  {"t": 2, "text": "[完成] eraser NG 道=L3 ID=7 完整畫面=20/25 瑕疵畫面=10 最高瑕疵信心=0.18 EID=b-7"}]
        arm = [{"t": 3, "text": "[right] L3 eraser → missed too_late ID=7 EID=a-7"}]
        show = presentation(vision, arm, "dry")
        self.assertEqual([(e["event_id"], e["arm"], e["reason"]) for e in show["events"]],
                         [("b-7", None, ""), ("a-7", "missed", "too_late")])

    def test_count_lines(self):
        counts = count_lines(["[完成] tape OK 道=L4 ID=2", "[完成] eraser NG 道=L3 ID=3", "x → missed box_not_set"])
        self.assertEqual((counts["ok"], counts["ng"], counts["missed"]), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
