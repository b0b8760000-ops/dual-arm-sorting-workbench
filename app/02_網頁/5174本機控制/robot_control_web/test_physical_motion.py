import math
import unittest
import numpy as np
from .planning import PlanningService
from .physical_motion import timed_sample, validate_motion,timing_summary
from .continuous_motion import create_continuous_curve,sample_continuous_curve,sample_continuous_time,verify_continuous_curve

class PhysicalMotionTest(unittest.TestCase):
    def test_vertical_leg_does_not_stop_at_each_ik_knot(self):
        motion=dict(arm_speed_deg_s=20,arm_accel_deg_s2=50,suction_delay_s=0,release_delay_s=0,belt_speed_mm_s=0)
        path=[[0,math.radians(a),math.radians(b),0,0,0] for a,b in [(0,0),(3,1),(6,2.5),(9,4.5),(12,7)]]
        result=timing_summary(dict(success=True,stages=[dict(name='lift',carrying=True,angles_rad=path)]),motion)
        self.assertEqual(len([s for s in result['segments'] if s['kind']=='move']),1,'one continuous vertical leg')

    def test_curve_bounds_continuity_and_no_overshoot(self):
        path=[[0,math.radians(a),math.radians(b),0,0,0] for a,b in [(0,0),(3,1),(3,1),(6,2.5),(4,4.5),(12,7)]]
        curve=create_continuous_curve(path,20,50,[85,60,65,200,200,450])
        for knot in curve['knots'][1:-1]:
            np.testing.assert_allclose(sample_continuous_curve(curve,knot-1e-10)['first'],sample_continuous_curve(curve,knot+1e-10)['first'],atol=1e-6)
        for u in np.linspace(0,1,2001):
            value=sample_continuous_time(curve,u*curve['duration_s'])
            self.assertLessEqual(max(abs(v)*180/math.pi for v in value['velocities_rad_s']),20.00001)
            self.assertLessEqual(max(abs(v)*180/math.pi for v in value['accelerations_rad_s2']),50.00001)
        self.assertEqual(sample_continuous_time(curve,0)['angles'],path[0])
        self.assertEqual(sample_continuous_time(curve,curve['duration_s'])['angles'],path[-1])
        self.assertIsNone(create_continuous_curve([path[0],path[0]],20,50,[85,60,65,200,200,450]))
        validation=dict(check=lambda q,s:dict(valid=False,reason='test obstacle'),tcp=lambda q:[0,0,q[1]],motionRadiusBounds=[100]*6,maxStepMm=1)
        with self.assertRaisesRegex(ValueError,'碰撞'):verify_continuous_curve(curve,dict(name='lift'),validation)
        validation['check']=lambda q,s:dict(valid=True,min_clearance=2)
        validation['tcp']=lambda q:[10*math.sin(15*q[1]),0,q[1]]
        with self.assertRaisesRegex(ValueError,'偏離'):verify_continuous_curve(curve,dict(name='lift'),validation)

    def test_full_six_axis_pose(self):
        p=PlanningService();q=np.array([.1,.2,-.3,.5,-.4,.2]);target=p.fk(q)['link6']
        out=p.ik_pose(target,q+np.array([.025,-.025,.025,-.025,.025,-.025]))
        self.assertTrue(out);self.assertGreater(abs(out[0][3]),.1)
        np.testing.assert_allclose(p.fk(out[0])['link6'],target,atol=.02)

    def test_missing_parameters_are_not_fabricated(self):
        motion=dict(arm_speed_deg_s=None,arm_accel_deg_s2=None,suction_delay_s=None,release_delay_s=None,belt_speed_mm_s=200/8.45)
        self.assertIsNone(validate_motion(motion,True)['arm_speed_deg_s'])
        with self.assertRaises(ValueError):validate_motion(motion)
        with self.assertRaises(ValueError):validate_motion(dict(motion,capture_mode='moving'),True)

    def test_timing_and_input_preservation(self):
        p=PlanningService();motion=dict(arm_speed_deg_s=20,arm_accel_deg_s2=40,suction_delay_s=.3,release_delay_s=.2,belt_speed_mm_s=200/8.45)
        out=p.plan(dict(product='correction_tape',ruler_s=920,belt_inset=61,motion=motion))
        self.assertTrue(out['success'],out);self.assertEqual(out['hardware_commands'],0)
        self.assertEqual(out['request']['motion']['capture_mode'],'stopped')
        self.assertGreater(out['timing']['duration_s'],0);self.assertEqual(out['timing']['calibration_status'],'parameters_only')
        self.assertEqual(out['timing']['clock_scale'],1)
        self.assertEqual(out['timing']['algorithm'],'continuous-vertical/v2')
        for name in ('descend_to_pick','lift','release_position','retreat'):
            moves=[s for s in out['timing']['segments'] if s['kind']=='move' and s['stage']==name]
            self.assertEqual(len(moves),1);self.assertEqual(moves[0]['verification']['status'],'sampled')
            middle = (moves[0]['start_s'] + moves[0]['end_s']) / 2
            sample = timed_sample(out, middle)
            self.assertEqual(sample['stage'], name)
            np.testing.assert_allclose(sample['angles_rad'], sample_continuous_time(
                moves[0]['curve'], middle - moves[0]['start_s'])['angles'])
            self.assertLessEqual(moves[0]['verification']['max_cartesian_deviation_mm'],.05)
            self.assertLessEqual(moves[0]['verification']['max_orientation_deviation_deg'],.05)
        holds=[s for s in out['timing']['segments'] if s['kind']=='hold']
        self.assertEqual(len(holds),2)
        self.assertAlmostEqual(sum(s['end_s']-s['start_s'] for s in holds),.5)
        for hold in holds:
            sample = timed_sample(out, (hold['start_s'] + hold['end_s']) / 2)
            self.assertEqual(sample['holding'], hold['reason'])
            self.assertEqual(sample['angles_rad'], out['stages'][hold['index']]['angles_rad'][-1])
        np.testing.assert_allclose(timed_sample(out, out['timing']['duration_s'])['angles_rad'],
                                   out['stages'][-1]['angles_rad'][-1], atol=1e-12)

    def test_import_recomputes_timing_and_does_not_trust_upload(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from .planning_tasks import create_planning_router
        p=PlanningService();motion=dict(arm_speed_deg_s=20,arm_accel_deg_s2=40,suction_delay_s=.3,release_delay_s=.2,belt_speed_mm_s=200/8.45)
        plan=p.plan(dict(product='eraser',ruler_s=920,belt_inset=61,motion=motion));expected=plan['timing']['duration_s'];plan['timing']['duration_s']=999
        app=FastAPI();app.include_router(create_planning_router(p))
        with TestClient(app) as client:
            result=client.post('/api/planning/import',json=plan)
            self.assertEqual(result.status_code,200,result.text)
            actual=result.json()
            self.assertAlmostEqual(actual['timing']['duration_s'],expected)
            self.assertFalse(actual['physical_approval']);self.assertEqual(actual['hardware_commands'],0)

if __name__=='__main__':unittest.main()
