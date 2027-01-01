import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from robot_control_web.app import create_app
from robot_control_web.hardware import HardwareManager
from robot_control_web.test_initialization_api import FakeStore


def forbidden(*a, **kw):
    raise AssertionError("No hardware may be used")


class SharedLeadTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)/"host"/"web"/"site"
        root.mkdir(parents=True)
        self.config = root.parent.parent/"08_動態吸取"/"config.json"
        self.config.parent.mkdir()
        self.original = {"timing": {"lead_time_s":2, "lock_before_s":.4}, "arms":{}, "belt":{"speed_mm_s":24.46}}
        self.config.write_text(json.dumps(self.original), "utf8")
        hardware = HardwareManager(forbidden, lambda: [], arm_factory=forbidden)
        self.client = TestClient(create_app(project_root=root, store=FakeStore(root/"store"), hardware=hardware))
        self.addCleanup(self.client.close)

    def test_both_read_the_same_setting(self):
        result=self.client.get("/api/dynamic-run").json()
        self.assertTrue(result["shared_lead_supported"])
        self.assertEqual(result["next_presentation_lead_s"], result["config"]["values"]["lead_time_s"])
        self.assertEqual(result["next_presentation_lead_s"], 2)

    def test_either_endpoint_changes_only_the_shared_field(self):
        for endpoint,value,source in [("lead-time",1.3,2),("presentation/lead-time",1.1,1.3)]:
            r=self.client.post("/api/dynamic-run/"+endpoint,json={"lead_time_s":value,"source_lead_time_s":source})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["next_presentation_lead_s"],value)
            expected=json.loads(json.dumps(self.original))
            expected["timing"]["lead_time_s"]=value
            self.assertEqual(json.loads(self.config.read_text("utf8")),expected)

    def test_stale_source_rejected(self):
        r=self.client.post("/api/dynamic-run/lead-time",json={"lead_time_s":1,"source_lead_time_s":3})
        self.assertEqual(r.status_code,409,r.text)
        self.assertEqual(json.loads(self.config.read_text("utf8")),self.original)

    def test_busy_rejected_without_changing_setting(self):
        with patch("robot_control_web.app.DynamicPickRunner.busy",return_value=True):
            r=self.client.post("/api/dynamic-run/lead-time",json={"lead_time_s":1})
        self.assertEqual(r.status_code,409,r.text)
        self.assertEqual(json.loads(self.config.read_text("utf8")),self.original)

    def test_range_rejected(self):
        for value in [0,6,"x"]:
            r=self.client.post("/api/dynamic-run/lead-time",json={"lead_time_s":value})
            self.assertEqual(r.status_code,422,r.text)


if __name__=="__main__":
    unittest.main()
