"""Synthetic curves test identification, rejection and provenance; no devices."""
import math
import unittest
import numpy as np

try:
    from robot_control_web.motion_analysis import analyze_record
except ModuleNotFoundError as error:
    if error.name != 'robot_control_web.motion_analysis': raise
    analyze_record=None


def synthetic_record(*,direction=1,step=.05,accel=10,decel=5,peak=5,cruise=2,joint=0):
    ta,td=peak/accel,peak/decel
    start=.5
    end=start+ta+cruise+td
    distance=peak*(cruise+(ta+td)/2)
    events=[dict(kind='command_request',seq=1,t_s=0.,command_id='cmd',path='/api/right-arm/joint-jog',payload={'joint':f'J{joint+1}','increment_deg':direction*distance,'speed':peak,'confirmed':True})]
    for time in np.arange(0,end+.51,step):
        t=max(0,float(time)-start)
        if t<=ta: q=.5*accel*t*t
        elif t<=ta+cruise: q=.5*peak*ta+peak*(t-ta)
        elif t<ta+cruise+td: q=distance-.5*decel*(ta+cruise+td-t)**2
        else:q=distance
        angles=[0.]*6;angles[joint]=direction*q
        events.append(dict(kind='sample',seq=len(events)+1,t_s=round(float(time),6),source='sdk_existing_status',joints_deg=angles,state='Idle' if time<=start+1e-8 or time>=end-1e-8 else 'Run'))
    events.append(dict(kind='command_response',seq=len(events)+1,t_s=end+.05,command_id='cmd',http_status=200))
    events.append(dict(kind='session_stopped',seq=len(events)+1,t_s=end+.5))
    events.sort(key=lambda e:e['t_s'])
    return dict(id='a'*32,state='stopped',model_revision='model1',scene_revision='scene1',controller_feedback='unknown_encoder_or_commanded',events=events)


class MotionAnalysisTests(unittest.TestCase):
    def setUp(self):self.assertIsNotNone(analyze_record,'Motion analysis is not implemented')

    def test_identifies_separate_acceleration_and_deceleration(self):
        result=analyze_record(synthetic_record())
        self.assertFalse(result['physical_approval'])
        self.assertFalse(result['auto_applied'])
        self.assertEqual(result['status'],'candidate_available')
        motion=result['segments'][0]
        self.assertEqual(motion['status'],'candidate')
        axis=motion['axes'][0]
        self.assertAlmostEqual(axis['fit']['speed_deg_s'],5,delta=.3)
        self.assertAlmostEqual(axis['fit']['accel_deg_s2'],10,delta=1.5)
        self.assertAlmostEqual(axis['fit']['decel_deg_s2'],5,delta=.8)
        self.assertLess(axis['fit']['validation_rmse_deg'],.05)
        self.assertEqual(result['candidates'][0]['joint'],'J1')
        self.assertEqual(result['candidates'][0]['source_record_id'],'a'*32)
        self.assertIn('not_hardware_limits',result['limitations'])

    def test_negative_direction_preserves_signed_trace_and_positive_accel_magnitude(self):
        result=analyze_record(synthetic_record(direction=-1,joint=2))
        axis=result['segments'][0]['axes'][0]
        self.assertEqual(axis['joint'],'J3')
        self.assertEqual(axis['direction'],-1)
        self.assertLess(min(v['velocity_deg_s'] for v in axis['trace'] if v['velocity_deg_s'] is not None),0)
        self.assertGreater(axis['fit']['accel_deg_s2'],0)

    def test_sparse_curve_has_no_acceleration_candidate(self):
        result=analyze_record(synthetic_record(step=.6))
        self.assertEqual(result['candidates'],[])
        self.assertNotEqual(result['segments'][0]['axes'][0]['status'],'candidate')
        self.assertIn('sparse_sampling',result['segments'][0]['axes'][0]['issues'])

    def test_initial_snapshot_and_static_only_have_no_invented_motion(self):
        record=synthetic_record()
        record['events']=[dict(kind='sample',seq=1,t_s=0,source='initial_cached_snapshot',joints_deg=[10]*6,state='Idle')]
        result=analyze_record(record)
        self.assertEqual(result['segments'],[])
        self.assertEqual(result['candidates'],[])
        self.assertEqual(result['quality']['fresh_samples'],0)
        self.assertEqual(result['quality']['cached_snapshots_ignored'],1)

    def test_triangular_move_does_not_claim_commanded_cruise_was_reached(self):
        result=analyze_record(synthetic_record(cruise=0,accel=5,decel=5))
        axis=result['segments'][0]['axes'][0]
        self.assertFalse(axis['fit']['cruise_observed'])
        self.assertIsNone(axis['fit']['cruise_speed_deg_s'])

    def test_gap_does_not_get_interpolated_into_acceleration_candidate(self):
        record=synthetic_record()
        record['events']=[e for e in record['events'] if not(e['kind']=='sample' and .7<e['t_s']<1.3)]
        result=analyze_record(record)
        self.assertEqual(result['candidates'],[])
        self.assertIn('sample_gap',result['segments'][0]['axes'][0]['issues'])
        trace=result['segments'][0]['axes'][0]['trace']
        self.assertTrue(any(p['velocity_deg_s'] is None for p in trace))

    def test_rejected_command_cannot_generate_a_candidate(self):
        record=synthetic_record()
        next(e for e in record['events'] if e['kind']=='command_response')['http_status']=422
        result=analyze_record(record)
        self.assertEqual(result['candidates'],[])
        self.assertEqual(result['segments'][0]['status'],'rejected_command')

    def test_duplicate_timestamps_and_invalid_data_are_reported(self):
        record=synthetic_record()
        original=next(e for e in record['events'] if e['kind']=='sample')
        record['events']+=[dict(original),dict(original,t_s=math.nan),dict(original,t_s=9,joints_deg=[math.inf]*6)]
        result=analyze_record(record)
        self.assertEqual(result['quality']['duplicate_timestamps'],1)
        self.assertEqual(result['quality']['invalid_samples'],2)
        import json
        json.dumps(result,allow_nan=False)

    def test_multi_axis_move_does_not_produce_single_axis_calibration(self):
        record=synthetic_record()
        for sample in record['events']:
            if sample['kind']=='sample':sample['joints_deg'][1]=sample['joints_deg'][0]*.5
        result=analyze_record(record)
        self.assertEqual(result['candidates'],[])
        self.assertIn('multi_axis_motion',result['segments'][0]['issues'])

    def test_motion_without_commands_is_visible_but_cannot_be_saved_as_candidate(self):
        record=synthetic_record();record['events']=[e for e in record['events'] if not e['kind'].startswith('command_')]
        result=analyze_record(record)
        self.assertTrue(result['segments'])
        self.assertEqual(result['candidates'],[])

    def test_multiple_commands_keep_directions_and_speeds_separate(self):
        first=synthetic_record();second=synthetic_record(direction=-1,peak=3)
        for event in second['events']:
            event['t_s']+=10
            if 'command_id' in event:event['command_id']='cmd2'
        first['events']+=second['events']
        result=analyze_record(first)
        self.assertEqual(len(result['segments']),2)
        self.assertEqual({c['command_speed_deg_s'] for c in result['candidates']},{3,5})

    def test_excessively_large_record_is_rejected_before_work(self):
        with self.assertRaises(ValueError):analyze_record(dict(events=[{}]*10001,state='stopped'))

    def test_requested_axis_mismatch_blocks_calibration(self):
        record=synthetic_record(joint=1)
        next(e for e in record['events'] if e['kind']=='command_request')['payload']['joint']='J1'
        result=analyze_record(record)
        self.assertEqual(result['candidates'],[])
        self.assertIn('command_axis_mismatch',result['segments'][0]['issues'])

    def test_abrupt_constant_speed_cannot_invent_resolved_acceleration(self):
        record=synthetic_record()
        for sample in record['events']:
            if sample['kind']=='sample':sample['joints_deg'][0]=max(0,min(10,(sample['t_s']-.5)*4))
        result=analyze_record(record)
        self.assertEqual(result['candidates'],[])

    def test_unfinished_record_produces_no_candidate(self):
        record=synthetic_record();record['state']='interrupted'
        self.assertEqual(analyze_record(record)['candidates'],[])


if __name__=='__main__':unittest.main()
