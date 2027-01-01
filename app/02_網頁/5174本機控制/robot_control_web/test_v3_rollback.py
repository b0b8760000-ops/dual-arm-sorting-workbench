from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from robot_control_web import studio
from robot_control_web.test_studio import CONFIG_TEXT
class Rollback(TestCase):
    def test_failure_after_recipe_and_config_restores_original_bytes(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            cfg=base/'config.json'
            cfg.write_text(CONFIG_TEXT,'utf8')
            s=studio.StudioService(base,cfg)
            before=cfg.read_bytes()
            preview=s.preview({'config':{'belt.speed_mm_s':20},'recipe':{'name':'isolated'}})
            write=studio._write_atomic
            def inject(path,text):
                if path==s.history_path:raise OSError('simulated disk failure')
                return write(path,text)
            with patch.object(studio,'_write_atomic',inject):
                with self.assertRaises(OSError):s.apply(preview['token'],True)
            self.assertEqual(before,cfg.read_bytes())
            self.assertFalse(s.recipe_path.exists())
            self.assertFalse(s.history_path.exists())
