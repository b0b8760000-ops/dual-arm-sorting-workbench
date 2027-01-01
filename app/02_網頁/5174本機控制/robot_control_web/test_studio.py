"""工作站工作室後端：配方、預覽寫入、還原、帶速檔位與紀錄（全部使用暫存檔，不碰正式設定）。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from robot_control_web.app import create_app
from robot_control_web.hardware import HardwareManager
from robot_control_web.motion_timing import dynamic_config_path
from robot_control_web.studio import StudioError, StudioService, parse_path, replace_values
from robot_control_web.test_initialization_api import FakeStore

CONFIG_TEXT = """{
  "belt": {
    "speed_mm_s": 24.46,
    "_speed_來源": "只量過 1 次",
    "speed_tolerance_ratio": 0.15
  },
  "lanes": [
    {"id": "L4", "arm": "right", "y_min_mm": 0, "y_max_mm": 67.5, "priority": 1},
    {"id": "L3", "arm": "right", "y_min_mm": 67.5, "y_max_mm": 125.5, "priority": 0}
  ],
  "camera": {"index": 3, "device_id": "cam-top", "exposure": null, "roi": [0, 225, 1280, 720]},
  "vision": {"model_path": "best (9).pt", "products": ["correction-tape", "eraser"], "defect_class": "defect",
             "conf_threshold": 0.25, "product_sizes_mm": {"eraser": [45, 20], "correction-tape": [112, 30]},
             "defect_conf_by_product": {"eraser": 0.15, "correction-tape": 0.25},
             "min_complete_frames": 5, "defect_ratio": 0.25},
  "render": {"api_url": "https://example.invalid", "api_key": "DO-NOT-EXPOSE"},
  "timing": {"lead_time_s": 2, "lateral_move_s": 3, "use_item_speed": true, "item_speed_weight": 0.5},
  "arms": {
    "right": {"enabled": true, "port": "COM3", "pick_x_mm": 840, "travel_speed_mm_min": 3000,
              "descend_speed_mm_min": 3000,
              "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90,
                                        "pick": {"eraser": 14, "correction-tape": 15}},
              "lanes": {"L3": {"x": 202.2, "y": 72.1, "belt_z": 37.72, "world_y": 96.5}},
              "align_to_item": true, "world_y_slope": [1.037, 0.014]},
    "left": {"enabled": false, "port": null, "travel_speed_mm_min": 3000, "descend_speed_mm_min": 3000,
             "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90,
                                       "pick": {"eraser": 14, "correction-tape": 15}},
             "lanes": {"L2": {"x": null, "y": null}}, "align_to_item": true}
  }
}
"""


class StudioServiceTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "arm-project" / "web" / "5174"
        self.root.mkdir(parents=True)
        self.config = dynamic_config_path(self.root)
        self.config.parent.mkdir(parents=True)
        self.config.write_text(CONFIG_TEXT, encoding="utf-8")
        (self.root / "models").mkdir()
        self.running = False
        self.service = StudioService(self.root, self.config, model_roots=[self.root / "models"],
                                     dynamic_running=lambda: self.running)

    def apply(self, payload):
        preview = self.service.preview(payload)
        return preview, self.service.apply(preview["token"], True)

    def test_default_recipe_lists_configured_arms_and_lanes(self):
        recipe = self.service.recipe()
        self.assertFalse(recipe["saved"])
        self.assertEqual([arm["id"] for arm in recipe["arms"]], ["right", "left"])
        self.assertEqual([lane["id"] for lane in recipe["lanes"]], ["L4", "L3"])
        self.assertEqual({product["id"] for product in recipe["products"]}, {"eraser", "correction-tape"})

    def test_overview_never_exposes_unlisted_values(self):
        overview = self.service.overview()
        text = json.dumps(overview, ensure_ascii=False)
        self.assertNotIn("DO-NOT-EXPOSE", text)
        self.assertNotIn("example.invalid", text)
        values = overview["config"]["values"]
        self.assertEqual(values["belt.speed_mm_s"], 24.46)
        self.assertEqual(values["lanes[1].y_max_mm"], 125.5)
        self.assertEqual(values["vision.products"], ["correction-tape", "eraser"])
        self.assertNotIn("arms.right.pick_x_mm", values)
        self.assertNotIn("belt._speed_來源", values)

    def test_belt_speed_write_keeps_comments_and_other_fields(self):
        before = json.loads(CONFIG_TEXT)
        preview, result = self.apply({"config": {"belt.speed_mm_s": 30.5}, "reason": "旋鈕調快"})
        self.assertEqual(preview["changes"], [{"target": "config", "path": "belt.speed_mm_s", "old": 24.46, "new": 30.5}])
        text = self.config.read_text(encoding="utf-8")
        self.assertIn('"_speed_來源": "只量過 1 次"', text)
        self.assertIn('"speed_mm_s": 30.5,', text)
        after = json.loads(text)
        before["belt"]["speed_mm_s"] = 30.5
        self.assertEqual(after, before)
        self.assertTrue(Path(result["backups"]["config"]).exists())
        self.assertEqual(json.loads(Path(result["backups"]["config"]).read_text(encoding="utf-8"))["belt"]["speed_mm_s"], 24.46)

    def test_nested_and_list_paths(self):
        self.apply({"config": {"lanes[0].y_max_mm": 66, "arms.left.heights_above_belt_mm.pick.eraser": 13,
                               "arms.left.align_to_item": False, "camera.exposure": -6,
                               "vision.defect_conf_by_product.correction-tape": 0.3,
                               "camera.roi": [0, 150, 1280, 720], "vision.product_sizes_mm.eraser": [46, 21]}})
        after = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(after["lanes"][0]["y_max_mm"], 66)
        self.assertEqual(after["arms"]["left"]["heights_above_belt_mm"]["pick"]["eraser"], 13)
        self.assertIs(after["arms"]["left"]["align_to_item"], False)
        self.assertEqual(after["camera"]["exposure"], -6)
        self.assertEqual(after["vision"]["defect_conf_by_product"]["correction-tape"], 0.3)
        self.assertEqual(after["camera"]["roi"], [0, 150, 1280, 720])
        self.assertEqual(after["vision"]["product_sizes_mm"]["eraser"], [46, 21])
        self.assertEqual(after["arms"]["right"], json.loads(CONFIG_TEXT)["arms"]["right"])

    def test_rejects_unlisted_out_of_range_and_new_fields(self):
        for payload, message in (
            ({"arms.right.pick_x_mm": 900}, "不能寫入"),
            ({"render.api_key": "x"}, "不能寫入"),
            ({"belt.speed_mm_s": 0}, "之間"),
            ({"arms.right.travel_speed_mm_min": 9000}, "之間"),
            ({"arms.middle.enabled": True}, "沒有"),
            ({"lanes[0].arm": "middle"}, "只能選"),
            ({"vision.products": ["pen"]}, "尺寸"),
            ({"vision.model_path": "../../secret.pt"}, "找不到"),
            ({"camera.roi": [0, 800, 1280, 720]}, "下邊"),
            ({"vision.product_sizes_mm.eraser": [45]}, "長、寬"),
        ):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(StudioError, message):
                    self.service.preview({"config": payload})
        self.assertEqual(self.config.read_text(encoding="utf-8"), CONFIG_TEXT)

    def test_conflict_when_file_changes_after_preview(self):
        preview = self.service.preview({"config": {"timing.lead_time_s": 1.8}})
        self.config.write_text(CONFIG_TEXT.replace("24.46", "25"), encoding="utf-8")
        with self.assertRaisesRegex(StudioError, "重新預覽"):
            self.service.apply(preview["token"], True)
        with self.assertRaisesRegex(StudioError, "過期"):
            self.service.apply(preview["token"], True)

    def test_requires_confirmation(self):
        preview = self.service.preview({"config": {"timing.lead_time_s": 1.8}})
        with self.assertRaisesRegex(StudioError, "確認"):
            self.service.apply(preview["token"], False)

    def test_recipe_save_and_undo(self):
        recipe = self.service.recipe()
        arms = recipe["arms"] + [{"id": "third", "name": "第三支手臂", "model": "WLKATA Mirobot", "port": None}]
        self.apply({"recipe": {"arms": arms, "name": "測試站"}, "config": {"belt.speed_mm_s": 20}})
        saved = json.loads((self.root / "studio_recipe.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["scale"]["arms"], 3)
        self.assertEqual(saved["name"], "測試站")
        undo = self.service.undo_preview()
        self.assertIn({"target": "config", "path": "belt.speed_mm_s", "old": 20, "new": 24.46}, undo["changes"])
        self.service.apply(undo["token"], True)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["belt"]["speed_mm_s"], 24.46)
        self.assertEqual(len(self.service.recipe()["arms"]), 2)
        with self.assertRaisesRegex(StudioError, "沒有可以還原"):
            self.service.undo_preview()

    def test_recipe_validation(self):
        with self.assertRaisesRegex(StudioError, "重複"):
            self.service.preview({"recipe": {"cameras": [{"id": "a"}, {"id": "a"}]}})
        with self.assertRaisesRegex(StudioError, "這一區"):
            self.service.preview({"recipe": {"secret": {}}})

    def test_reports_running_dynamic_program(self):
        self.running = True
        preview, result = self.apply({"config": {"belt.speed_mm_s": 26}})
        self.assertTrue(preview["dynamic_running"])
        self.assertTrue(result["dynamic_running"])

    def test_presets(self):
        presets = self.service.save_preset({"name": "旋鈕第 3 格", "speed_mm_s": 24.5})
        self.assertEqual(presets[0]["speed_mm_s"], 24.5)
        presets = self.service.save_preset({"id": presets[0]["id"], "name": "旋鈕第 3 格", "speed_mm_s": 25})
        self.assertEqual(len(presets), 1)
        self.assertEqual(self.service.delete_preset(presets[0]["id"]), [])
        with self.assertRaises(StudioError):
            self.service.save_preset({"name": "", "speed_mm_s": 3})

    def test_speed_from_run_and_records(self):
        (self.config.parent / "vision_result.csv").write_text(
            "event_id,timestamp,product,status,lane,speed_mm_s,full_speed_mm_s\n"
            "a,t1,eraser,OK,L3,24.0,24.4\nb,t2,eraser,NG,L4,30,30.2\nc,t3,eraser,UNDECIDED,L3,,\n",
            encoding="utf-8")
        (self.config.parent / "arm_result.csv").write_text(
            "time,mode,arm,event_id,lane,product,result,reason\nt3,dry,right,b,L4,eraser,picked,\n", encoding="utf-8")
        speed = self.service.speed_from_run()
        self.assertEqual(speed["count"], 2)
        self.assertEqual(speed["outside_tolerance"], 1)
        records = self.service.records()
        self.assertEqual([item["event_id"] for item in records["items"]], ["a", "b", "c"])
        self.assertEqual(records["items"][1]["arm"]["result"], "picked")


class StudioPathTest(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(parse_path("lanes[2].y_min_mm"), ["lanes", 2, "y_min_mm"])
        self.assertEqual(parse_path("vision.defect_conf_by_product.correction-tape"),
                         ["vision", "defect_conf_by_product", "correction-tape"])
        with self.assertRaises(StudioError):
            parse_path("a..b[")

    def test_replace_values_handles_strings_with_braces(self):
        text = '{"_note": "x } { [", "a": {"b": 1.5, "c": "q"}, "d": [1, {"e": true}]}'
        updated = replace_values(text, {("a", "b"): 2, ("d", 1, "e"): False, ("a", "c"): "新"})
        self.assertEqual(json.loads(updated), {"_note": "x } { [", "a": {"b": 2, "c": "新"}, "d": [1, {"e": False}]})


class StudioRouteTest(unittest.TestCase):
    def test_routes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "arm-project" / "web" / "5174"
            root.mkdir(parents=True)
            config = dynamic_config_path(root)
            config.parent.mkdir(parents=True)
            config.write_text(CONFIG_TEXT, encoding="utf-8")

            def forbidden(*args):
                raise AssertionError("studio routes must not touch hardware")

            hardware = HardwareManager(forbidden, lambda: [], arm_factory=forbidden)
            client = TestClient(create_app(store=FakeStore(root / "store"), hardware=hardware, project_root=root))
            overview = client.get("/api/studio/recipe").json()
            self.assertEqual(overview["config"]["values"]["belt.speed_mm_s"], 24.46)
            self.assertIn("workstation", overview)
            self.assertEqual(client.post("/api/studio/recipe/preview", json={"config": {"render.api_url": "x"}}).status_code, 400)
            preview = client.post("/api/studio/recipe/preview", json={"config": {"belt.speed_mm_s": 22}}).json()
            self.assertEqual(client.post("/api/studio/recipe/apply", json={"token": preview["token"]}).status_code, 400)
            applied = client.post("/api/studio/recipe/apply", json={"token": preview["token"], "confirmed": True}).json()
            self.assertTrue(applied["applied"])
            self.assertEqual(applied["overview"]["config"]["values"]["belt.speed_mm_s"], 22)
            self.assertEqual(client.post("/api/studio/belt-presets", json={"name": "慢", "speed_mm_s": 12}).status_code, 200)
            self.assertEqual(len(client.get("/api/studio/belt-presets").json()["presets"]), 1)
            self.assertEqual(client.get("/api/studio/belt-speed/from-run").json()["count"], 0)
            self.assertEqual(client.get("/api/studio/records").json()["count"], 0)


if __name__ == "__main__":
    unittest.main()
