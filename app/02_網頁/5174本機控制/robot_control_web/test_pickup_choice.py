import unittest, json, tempfile
from pathlib import Path
from types import SimpleNamespace
from robot_control_web.dynamic_pick_runner import LeftTransferCheck

class PickupChoice(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p=Path(tmp.name)/"config.json"
        self.data={"arms":{side:dict(follow_belt=True,continuous_path=True,world_x_slope=[0,1],stage1_dry_verified=False) for side in ("left","right")},"timing":{"vacuum_dwell_s":0.3},"belt":{"speed_mm_s":24.46}}
        self.p.write_text(json.dumps(self.data))
        self.rows=[]
        self.runner=SimpleNamespace(folder=self.p.parent,arm=SimpleNamespace(status=lambda:{"exit_code":0},current_rows=lambda:self.rows),mode="dry",busy=lambda:False)
        self.t=LeftTransferCheck("right")

    def prepare(self, mode, skip=False):
        return self.t.prepare(self.runner,mode,["right"],skip,None)

    def test_stationary_default(self):
        self.assertFalse(self.prepare("dry")["arms"]["right"]["follow_belt"])
        self.assertIsNone(self.prepare("live"))

    def test_follow_gate(self):
        self.t.choose(True)
        with self.assertRaises(ValueError):self.prepare("live")
        self.assertTrue(self.prepare("dry")["arms"]["right"]["follow_belt"])
        for pair in self.t.status(self.runner)["missing"]:
            self.rows.append({"text":f"[right] {pair} → picked 1"})
        self.assertEqual(len(self.t.status(self.runner)["missing"]),4)
        self.rows[:]=[row for pair in self.t.status(self.runner)["missing"] for row in ({"text":f"[right] FOLLOW_OK {pair}"},{"text":f"[right] {pair} → picked 1"})]
        self.assertFalse(self.t.status(self.runner)["missing"])
        self.t.approved=True
        opts=self.prepare("live")["arms"]
        self.assertTrue(opts["right"]["stage1_dry_verified"] and opts["right"]["follow_belt"])
        self.assertEqual(opts["left"],self.data["arms"]["left"])
        self.assertEqual(json.loads(self.p.read_text()),self.data)
        self.p.write_text(json.dumps(self.data)+" ")
        with self.assertRaises(ValueError):self.prepare("live")
        self.t.choose(False)
        self.assertIsNone(self.prepare("live"))

    def test_no_box_and_invalid_slope(self):
        self.t.choose(True)
        self.prepare("dry",True)
        self.assertIsNone(self.t.source)
        self.data["arms"]["right"]["world_x_slope"]=[0,0]
        self.p.write_text(json.dumps(self.data))
        with self.assertRaises(ValueError):self.prepare("dry")
