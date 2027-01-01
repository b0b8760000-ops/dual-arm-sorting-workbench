import tempfile
import unittest
from pathlib import Path

from robot_control_web.overhead_models import OverheadModelCatalog, validate_mapping


class OverheadModelCatalogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "models").mkdir()
        (self.root / "models" / "best_9.pt").write_bytes(b"builtin")
        self.catalog = OverheadModelCatalog(
            self.root, inspector=lambda _: {"task": "detect", "classes": ["bottle", "scratch"]}
        )

    def test_builtin_model_is_selectable_and_mapped(self):
        entry = self.catalog.get("best_9")
        self.assertTrue(entry["mapping_ready"])
        self.assertEqual(entry["mapping"]["NG-correcton-tape"]["role"], "defective_product")

    def test_upload_stays_in_model_directory_and_requires_class_roles(self):
        source = self.root / "incoming.pt"
        source.write_bytes(b"new checkpoint")
        entry = self.catalog.register_temp(source, r"..\..\trained.pt")
        self.assertFalse(entry["mapping_ready"])
        self.assertTrue(entry["path"].is_file())
        self.assertEqual(entry["path"].parent, self.root / "models" / "user")
        self.assertEqual(entry["name"], "trained.pt")
        mapping = {"bottle": {"role": "product", "product": "瓶子"},
                   "scratch": {"role": "defect"}}
        configured = self.catalog.set_mapping(entry["id"], mapping)
        self.assertTrue(configured["mapping_ready"])
        self.assertEqual(self.catalog.get(entry["id"])["mapping"], mapping)

    def test_unmapped_class_and_absent_product_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "every model class"):
            validate_mapping(["bottle", "scratch"], {"bottle": {"role": "product", "product": "瓶子"}})
        with self.assertRaisesRegex(ValueError, "whole product"):
            validate_mapping(["scratch"], {"scratch": {"role": "defect"}})

    def test_unsupported_model_task_is_reported(self):
        self.catalog.inspector = lambda _: {"task": "classify", "classes": ["good"]}
        source = self.root / "incoming.pt"
        source.write_bytes(b"checkpoint")
        with self.assertRaisesRegex(ValueError, "not supported"):
            self.catalog.register_temp(source, "trained.pt")
        self.assertFalse((self.root / "models" / "user").exists())


if __name__ == "__main__":
    unittest.main()
