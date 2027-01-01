"""Mathematical and fail-closed checks; never import hardware or the web app."""
import json
import math
from pathlib import Path
import unittest
import tempfile
import shutil
import numpy as np
from robot_control_web.planning import PlanningService, sat_separation

FIXTURE = Path(__file__).with_name('planning_assets') / 'planner-reference.json'

class PlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.planner = PlanningService()
        cls.fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        legacy=json.loads(FIXTURE.with_name('legacy-workcell.json').read_text(encoding='utf-8'))
        cls.legacy=PlanningService(model=cls.planner.model,scene=legacy)

    def test_fk_j2_golden(self):
        for pose in self.fixture['poses']:
            np.testing.assert_allclose(self.planner.tcp(pose['angles_rad']),pose['tcp'],atol=1e-8)
            for name in ('body','rod'):
                np.testing.assert_allclose(self.planner.fk(pose['angles_rad'])[name],pose[name],atol=1e-8)
            check=self.legacy.state(pose['angles_rad'])
            self.assertEqual(check['valid'],pose['state'][0])
            self.assertAlmostEqual(check['min_clearance'],pose['state'][1],places=7)

    def test_ik_roundtrip(self):
        for point in ([180,0,16],[-20,-180,140],[-20,180,85],[140,-210,140]):
            solutions=self.planner.ik(point)
            self.assertTrue(solutions)
            for q in solutions:
                self.assertEqual(q[3],0)
                np.testing.assert_allclose(self.planner.tcp(q),point,atol=.02)
        self.assertEqual(self.planner.ik([1000,0,0]),[])

    def test_environment_and_self_collision_reference(self):
        for pose in self.fixture['collision_states']:
            state=self.legacy.state(pose['angles_rad'])
            self.assertFalse(state['valid']);self.assertEqual(state['reason'],pose['reason'])
            self.assertAlmostEqual(state['min_clearance'],pose['min_clearance'],places=7)

    def test_sat_and_payload(self):
        box=lambda x: dict(centre=[x,0,0],half=[1,1,1],rotation=np.eye(3).tolist())
        self.assertAlmostEqual(sat_separation(box(0),box(3)),1)
        self.assertAlmostEqual(sat_separation(box(0),box(1)),-1)
        self.assertAlmostEqual(sat_separation(box(0),box(2)),0)
        q=self.planner.ik([180,0,16])[0]
        self.assertTrue(self.planner.state(q,'correction_tape')['valid'])
        self.assertFalse(self.planner.state(q,[112,30,50])['valid'])

    def test_invalid_request_and_stale_revision(self):
        default=self.planner.scene['default_pick']
        for request in (None,{},dict(product='bad',ruler_s=915,belt_inset=61),
                        dict(product=['eraser'],ruler_s=915,belt_inset=61),
                        dict(product='eraser',ruler_s=True,belt_inset=61),
                        dict(product='eraser',ruler_s=math.nan,belt_inset=61),
                        dict(product='eraser',ruler_s=915,belt_inset=math.inf),
                        dict(product='eraser',ruler_s='915',belt_inset=61),
                        dict(product='eraser',ruler_s=10**1000,belt_inset=61),
                        dict(product='eraser',ruler_s=915,belt_inset=0),
                        dict(product='correction_tape',ruler_s=10,belt_inset=61),
                        dict(**default,scene_revision='old'),dict(**default,model_revision='old'),
                        dict(**default,angles_rad=[0]*6)):
            out=self.planner.plan(request)
            self.assertFalse(out['success']);self.assertEqual(out['stages'],[])
            self.assertEqual(out['failed_stage'],'validation')
            self.assertFalse(out['physical_approval']);self.assertEqual(out['hardware_commands'],0)
            json.dumps(out,allow_nan=False)

    def test_failed_reach_has_no_partial_replay(self):
        out=self.planner.plan(dict(product='eraser',ruler_s=500,belt_inset=61))
        self.assertFalse(out['success']);self.assertEqual(out['stages'],[])
        self.assertNotEqual(out['failed_stage'],'validation')

    def test_reference_cycles_and_actual_tcp_length(self):
        for f in self.fixture['cycles']:
            out=self.legacy.plan(f['request'])
            self.assertTrue(out['success'],out)
            self.assertEqual(len(out['stages']),8)
            self.assertAlmostEqual(out['joint_travel'],f['joint_travel'],places=7)
            self.assertAlmostEqual(out['min_clearance'],f['min_clearance'],places=7)
            length=0.
            for stage,expected in zip(out['stages'],f['stages']):
                self.assertEqual(stage['name'],expected['name']);self.assertEqual(stage['carrying'],expected['carrying'])
                np.testing.assert_allclose(stage['angles_rad'][0],expected['start'],atol=1e-8)
                np.testing.assert_allclose(stage['angles_rad'][-1],expected['end'],atol=1e-8)
                self.assertEqual(len(stage['angles_rad']),expected['samples'])
                angles=np.array(stage['angles_rad'])
                motion=np.abs(np.diff(angles,axis=0)) @ np.array(self.planner.scene['search']['motion_radius_bounds'])
                self.assertLessEqual(float(motion.max()),4+1e-9)
                points=np.array([self.planner.tcp(q) for q in angles])
                length+=float(np.linalg.norm(np.diff(points,axis=0),axis=1).sum())
            self.assertAlmostEqual(out['tcp_path_mm'],length,places=7)
            self.assertEqual(out['stages'][-1]['angles_rad'][-1],[0]*6)
            self.assertLessEqual(out['checked_states'],out['limits']['max_checked_states'])
            json.dumps(out,allow_nan=False)

    def test_right_side_conveyor_direction_and_pickup(self):
        scene=self.planner.scene
        self.assertEqual(scene['conveyor_x_sign'],-1)
        self.assertEqual(scene['base_s'],920)
        belt=next(o for o in self.planner.obstacles if o['name']=='belt')
        self.assertAlmostEqual(belt['centre'][1]-belt['half'][1],-560)
        self.assertAlmostEqual(belt['centre'][1]+belt['half'][1],920)
        for box in scene['boxes']:
            self.assertEqual(box['centre'][1],-(box['ruler_s']-scene['base_s']))
        out=self.planner.plan(dict(product='eraser',ruler_s=1060,belt_inset=61))
        self.assertTrue(out['success'],out)
        self.assertEqual(out['pick_mm'],[180,-140,15])
        self.assertFalse(out['physical_approval']);self.assertEqual(out['hardware_commands'],0)

    def test_snapshot_and_bad_joint_input(self):
        source=json.loads(json.dumps(self.planner.scene))
        planner=PlanningService(model=self.planner.model,scene=source)
        source['boxes'][0]['centre'][0]=999
        self.assertEqual(planner.scene['boxes'][0]['centre'][0],-20)
        self.assertFalse(planner.state([100,0,0,0,0,0])['valid'])
        with self.assertRaises(ValueError):planner.tcp([math.nan,0,0,0,0,0])

    def test_unsupported_scene_family_fails_closed(self):
        for key,value,section in (('product_yaw_deg',0,'assumed'),('cycle_start_degrees',[1,0,0,0,0,0],'assumed'),('table_minus_belt_z',1,'measured')):
            source=self.planner.scene;source[section][key]=value
            with self.assertRaisesRegex(ValueError,'Unsupported workcell'):
                PlanningService(model=self.planner.model,scene=source)

    def test_asset_integrity_rejects_manual_edits_without_revision(self):
        assets=Path(__file__).with_name('planning_assets')
        with tempfile.TemporaryDirectory() as temp:
            for name in ('workcell.json','collision-model.json','integrity.json'):shutil.copyfile(assets/name,Path(temp)/name)
            changed=json.loads((Path(temp)/'workcell.json').read_text(encoding='utf-8'))
            changed['measured']['rail_height']+=1
            (Path(temp)/'workcell.json').write_text(json.dumps(changed),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'integrity'):
                PlanningService(temp)

if __name__=='__main__':unittest.main()
