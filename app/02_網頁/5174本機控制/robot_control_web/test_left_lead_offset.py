import json
import tempfile
import unittest
from pathlib import Path

from .motion_timing import set_timing_number
from .retained_arm_run import install_left_lead_offset, left_lead_offset, load_program

DYNAMIC_FOLDER = Path(__file__).resolve().parents[3] / "08_動態吸取"


class FakeScheduler:
    def __init__(self, lead_s):
        self.lead_s = lead_s


class FakeWorker:
    def __init__(self, name, acfg, pts, cfg, *rest, **options):
        self.name_ = name
        self.lead_s = float(cfg["timing"]["lead_time_s"])
        self.scheduler = FakeScheduler(self.lead_s)


def workers(offset=None, shared=2.0):
    program = {"ArmWorker": FakeWorker, "print": lambda *a, **k: None}
    install_left_lead_offset(program)
    timing = {"lead_time_s": shared}
    if offset is not None:
        timing["left_lead_offset_s"] = offset
    cfg = {"timing": timing}
    return {name: program["ArmWorker"](name, {}, [], cfg) for name in ("left", "right")}


class LeftLeadOffsetTest(unittest.TestCase):
    def test_missing_or_zero_changes_nothing(self):
        for offset in (None, 0, 0.0):
            made = workers(offset)
            for worker in made.values():
                self.assertEqual(worker.lead_s, 2.0)
                self.assertEqual(worker.scheduler.lead_s, 2.0)

    def test_only_left_arm_gets_offset(self):
        made = workers(0.35)
        self.assertEqual(made["left"].lead_s, 2.35)
        self.assertEqual(made["left"].scheduler.lead_s, 2.35)
        self.assertEqual(made["right"].lead_s, 2.0)
        self.assertEqual(made["right"].scheduler.lead_s, 2.0)

    def test_negative_offset_allowed(self):
        self.assertEqual(workers(-0.2)["left"].lead_s, 1.8)

    def test_out_of_range_refused(self):
        for bad in (2.5, -1.5, True, "0.3", float("nan")):
            with self.assertRaises(ValueError):
                left_lead_offset({"timing": {"left_lead_offset_s": bad}})
        with self.assertRaises(ValueError):
            workers(-1.0, shared=1.0)   # total 0.0 s is below 0.1 s

    def test_real_program_keeps_right_worker_class_chain(self):
        program = load_program(DYNAMIC_FOLDER)
        self.assertEqual(program["ArmWorker"].__name__, "LeftLeadWorker")


class SetTimingNumberTest(unittest.TestCase):
    SAMPLE = ('{\n  "belt": {"speed_mm_s": 20},\n  "timing": {\n    "lead_time_s": 2,\n'
              '    "_lead_time_說明": "保留",\n    "lateral_move_s": 3\n  }\n}\n')

    def test_inserts_after_lead_and_then_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(self.SAMPLE, encoding="utf-8")
            result = set_timing_number(path, "left_lead_offset_s", 0.3)
            text = path.read_text(encoding="utf-8")
            self.assertIn('    "lead_time_s": 2,\n    "left_lead_offset_s": 0.3,\n    "_lead_time_說明"', text)
            self.assertEqual(Path(result["backup"]).read_text(encoding="utf-8"), self.SAMPLE)
            set_timing_number(path, "left_lead_offset_s", -0.25)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["timing"]["left_lead_offset_s"], -0.25)
            self.assertEqual(data["timing"]["lead_time_s"], 2)
            self.assertEqual(data["timing"]["_lead_time_說明"], "保留")
            self.assertEqual(path.read_text(encoding="utf-8").count("left_lead_offset_s"), 1)


if __name__ == "__main__":
    unittest.main()
