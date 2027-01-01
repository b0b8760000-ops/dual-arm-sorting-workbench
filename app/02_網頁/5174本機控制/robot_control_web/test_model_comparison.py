import json
import math
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from threading import Event, Thread

try:
    from robot_control_web.model_comparison import ComparisonRecorder, create_comparison_router
except ModuleNotFoundError as error:
    if error.name != 'robot_control_web.model_comparison':
        raise
    ComparisonRecorder = None


class Arm:
    connected = True
    def __init__(self):
        self.queries = 0
        self.commands = []
        self.status = SimpleNamespace(state='Idle', angle=SimpleNamespace(a=0,b=0,c=0,x=0,y=0,z=0), cartesian=SimpleNamespace(x=198,y=0,z=230,a=0,b=0,c=0))
    def _set_status(self, status):
        self.status = status
    def get_status(self, *, disable_debug=False):
        self._set_status(self.status)
        return self.status
    def send_cmd_get_status(self, *, disable_debug):
        self.queries += 1
        return 'status'
    def _parse_status(self, raw):
        return True, self.status


class SdkConnectionArm:
    """WLKATA SDK exposes is_connected, with no connected attribute."""
    __init__ = Arm.__init__
    _set_status = Arm._set_status
    get_status = Arm.get_status
    send_cmd_get_status = Arm.send_cmd_get_status
    _parse_status = Arm._parse_status
    @property
    def is_connected(self):
        return self.device.serial_device.is_open


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(ComparisonRecorder, 'Comparison recording feature has not been implemented')
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.arm = Arm()
        self.ready = True
        self.locked = False
        @contextmanager
        def guard():
            if self.locked:
                raise RuntimeError('busy')
            yield
        self.recorder = ComparisonRecorder(Path(self.temp.name), lambda:self.arm, lambda:self.ready, guard)
        self.addCleanup(self.recorder.close)

    def test_independent_angle_session_spans_initialization_and_later_motion(self):
        self.ready = False
        self.arm = None
        run = self.recorder.start({"mode": "angles", "name": "six axes"})
        self.arm = Arm()
        self.recorder.attach_angle_arm(self.arm)
        self.arm.status.state = "Home"
        self.arm.status.angle.a = 19
        self.recorder.observe_initialization_command("$H")
        self.recorder.observe_initialization_status("<Home,Angle(ABCDXYZ):raw>", self.arm.status)
        self.recorder.observe_initialization_status("incomplete reply", None)
        self.arm.status.state = "Run"
        self.arm.status.angle.a = 32
        self.arm._set_status(self.arm.status)
        self.recorder.stop()
        record = self.recorder.get(run["id"])
        samples = [e for e in record["events"] if e["kind"] == "sample"]
        self.assertEqual(record["mode"], "angles")
        self.assertEqual([19, 32], [s["joints_deg"][0] for s in samples])
        self.assertEqual("<Home,Angle(ABCDXYZ):raw>", samples[0]["raw_reply"])
        self.assertEqual(2, record["summary"]["sample_count"])
        self.assertTrue(any(e.get("command") == "$H" for e in record["events"]))
        self.assertTrue(any(e.get("raw_reply") == "incomplete reply" for e in record["events"]))
        self.assertEqual(self.arm.queries, 0)
        self.assertEqual(self.arm.commands, [])
        self.assertEqual(self.recorder.listing()["records"][0]["mode"], "angles")
        self.assertIn("32.0", self.recorder.csv(run["id"]))

    def test_sdk_connection_property_records_until_transport_disconnects(self):
        self.arm=SdkConnectionArm()
        self.arm.device=SimpleNamespace(serial_device=SimpleNamespace(is_open=True))
        run=self.recorder.start({'name':'SDK connection','interval_ms':200})
        self.arm._set_status(self.arm.status)
        time.sleep(.3)
        self.assertEqual(self.recorder.listing()['active_id'],run['id'])
        self.arm.device.serial_device.is_open=False
        time.sleep(.3)
        self.assertIsNone(self.recorder.listing()['active_id'])
        self.assertEqual(self.recorder.get(run['id'])['stop_reason'],'disconnected_or_uninitialized')
        self.assertEqual(self.arm.queries,0)
        self.assertEqual(self.arm.commands,[])

    def test_sdk_closed_transport_cannot_start_even_when_initialized(self):
        self.arm=SdkConnectionArm()
        self.arm.device=SimpleNamespace(serial_device=SimpleNamespace(is_open=False))
        with self.assertRaises(ValueError):self.recorder.start({'name':'closed SDK'})
        self.assertIsNone(self.recorder.active)
        self.assertEqual(self.arm.queries,0)

    def test_start_sends_no_sdk_queries_and_records_labeled_cached_fk(self):
        record = self.recorder.start({'name':'baseline', 'interval_ms':500, 'duration_s':30})
        self.recorder.capture_once()
        record = self.recorder.get(record['id'])
        self.assertFalse(record['physical_approval'])
        self.assertEqual(self.arm.commands, [])
        self.assertEqual(self.arm.queries, 0)
        sample = next(e for e in record['events'] if e['kind']=='sample')
        self.assertEqual(sample['source'],'initial_cached_snapshot')
        self.assertEqual(sample['joints_deg'], [0]*6)
        self.assertAlmostEqual(sample['model_tcp_base_mm'][0],198.43653,places=3)
        self.assertIsNone(record['summary']['position_rmse_mm'])
        self.assertEqual(record['summary']['measurement_count'], 0)

    def test_passive_sdk_status_during_lock_and_hook_restoration(self):
        original = self.arm._set_status
        run = self.recorder.start({'name':'motion'})
        self.locked = True
        self.arm.status.state = 'Run'
        self.arm.status.angle.a = 10
        self.arm._set_status(self.arm.status)
        self.recorder.capture_once()
        self.recorder.stop()
        record = self.recorder.get(run['id'])
        self.assertTrue(any(e['kind']=='sample' and e['source']=='sdk_existing_status' and e['joints_deg'][0]==10 for e in record['events']))
        self.assertFalse(any(e['kind']=='gap' and e['reason']=='controller_busy' for e in record['events']))
        self.assertEqual(self.arm._set_status, original)
        self.assertEqual(self.arm.commands, [])

    def test_external_measurement_needs_frame_and_stable_sample_and_persists(self):
        run = self.recorder.start({'name':'measurement'})
        self.arm._set_status(self.arm.status)
        self.recorder.capture_once()
        self.recorder.stop()
        record = self.recorder.get(run['id'])
        sample = next(e for e in record['events'] if e['kind']=='sample' and e['source']=='sdk_existing_status')
        data = dict(sample_id=sample['seq'], xyz_mm=[v+1 for v in sample['model_tcp_base_mm']], source='ruler', frame_confirmed=False)
        with self.assertRaises(ValueError): self.recorder.measure(run['id'], data)
        data['frame_confirmed'] = True
        result = self.recorder.measure(run['id'], data)
        self.assertAlmostEqual(result['summary']['position_rmse_mm'], math.sqrt(3))
        self.assertFalse(result['physical_approval'])
        on_disk = json.loads((Path(self.temp.name)/run['id']/'record.json').read_text('utf-8'))
        self.assertEqual(len(on_disk['measurements']),1)
        self.assertIn('model_revision',on_disk)
        self.assertIn('model_tcp_z_mm',self.recorder.csv(run['id']))

    def test_refuses_disconnected_or_uninitialized_and_invalid_settings(self):
        self.ready=False
        with self.assertRaises(ValueError): self.recorder.start({'name':'no'})
        self.ready=True
        for payload in ({'interval_ms':0},{'duration_s':float('nan')},{'interval_ms':True},{'duration_s':301}):
            with self.assertRaises(ValueError): self.recorder.start(payload)
        self.assertEqual(self.arm.queries,0)

    def test_default_background_does_not_compete_for_serial_lock(self):
        self.recorder.start({'name':'passive','interval_ms':200})
        queries=self.arm.queries
        self.assertEqual(queries,0)
        time.sleep(0.25)
        self.assertEqual(self.arm.queries,queries)

    def test_passive_recording_ends_on_disconnect(self):
        run=self.recorder.start({'name':'disconnect','interval_ms':200})
        self.arm.connected=False
        time.sleep(0.3)
        self.assertIsNone(self.recorder.listing()['active_id'])
        self.assertEqual(self.recorder.get(run['id'])['stop_reason'],'disconnected_or_uninitialized')

    def test_failed_initial_capture_rolls_back_observer_and_active_state(self):
        original=self.arm._set_status
        write=self.recorder._write
        count=0
        def fail_second(record):
            nonlocal count
            count+=1
            if count>=2: raise OSError('disk full')
            write(record)
        self.recorder._write=fail_second
        try:
            with self.assertRaises(OSError): self.recorder.start({'name':'disk failure'})
            self.assertIsNone(self.recorder.active)
            self.assertEqual(self.arm._set_status,original)
        finally:
            self.recorder._write=write

    def test_command_observation_does_not_wait_for_recorder_disk_lock(self):
        self.recorder.start({'name':'lock'})
        complete=Event()
        def observe():
            token=self.recorder.command_request('/api/motion/stop',{})
            self.recorder.command_response(token,200)
            complete.set()
        worker=Thread(target=observe)
        try:
            with self.recorder.lock:
                worker.start()
                self.assertTrue(complete.wait(0.2),'Command observation blocked on recorder lock')
        finally:
            worker.join(timeout=1)

    def test_command_events_are_intent_and_response_not_physical_completion(self):
        run=self.recorder.start({'name':'commands'})
        token=self.recorder.command_request('/api/right-arm/joint-target',{'pose':{'J1':10},'speed':20,'secret':'omit'})
        self.recorder.command_response(token,200)
        self.recorder.stop()
        events=self.recorder.get(run['id'])['events']
        command=next(e for e in events if e['kind']=='command_request')
        self.assertNotIn('secret',command['payload'])
        self.assertTrue(any(e['kind']=='command_response' and e['command_id']==token for e in events))
        self.assertFalse(any(e['kind']=='motion_completed' for e in events))

    def test_history_after_restart_and_recording_is_marked_interrupted(self):
        run=self.recorder.start({'name':'interrupted'})
        self.recorder.close()
        record=json.loads((Path(self.temp.name)/run['id']/'record.json').read_text('utf-8'))
        self.assertEqual(record['state'],'stopped')
        record['state']='recording'
        (Path(self.temp.name)/run['id']/'record.json').write_text(json.dumps(record),encoding='utf-8')
        restarted=ComparisonRecorder(Path(self.temp.name),lambda:self.arm,lambda:True,self.recorder.guard)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.get(run['id'])['state'],'interrupted')

    def test_stop_automatically_saves_analysis_without_device_queries(self):
        run=self.recorder.start({'name':'automatic analysis'})
        self.arm._set_status(self.arm.status)
        self.recorder.stop()
        result=self.recorder.get(run['id'])
        self.assertIn('motion_analysis',result)
        self.assertEqual(result['motion_analysis']['status'],'insufficient_data')
        self.assertEqual(self.arm.queries,0)
        self.assertEqual(self.arm.commands,[])

    def test_stop_does_not_finish_a_new_record_started_during_old_analysis(self):
        run=self.recorder.start({'name':'first'})
        entered,release=Event(),Event()
        original=self.recorder.analyze
        def delayed(record_id):
            if record_id==run['id']:
                entered.set()
                release.wait(4)
            return original(record_id)
        self.recorder.analyze=delayed
        errors=[]
        def stop_first():
            try:self.recorder.stop()
            except Exception as error:errors.append(error)
        stopper=Thread(target=stop_first)
        stopper.start()
        try:
            self.assertTrue(entered.wait(1))
            newer=self.recorder.start({'name':'second'})
            release.set()
            stopper.join(2)
            self.assertEqual(errors,[])
            self.assertEqual(self.recorder.listing()['active_id'],newer['id'])
        finally:
            release.set()
            stopper.join(2)

    def test_candidate_save_requires_real_candidate_and_keeps_evidence(self):
        from robot_control_web.test_motion_analysis import synthetic_record
        record=synthetic_record()
        record.update(name='synthetic curve',started_at='2026-10-15T00:00:00+00:00',ended_at='2026-10-15T00:01:00+00:00',measurements=[])
        self.recorder._write(record)
        result=self.recorder.analyze(record['id'])
        self.assertEqual(result['status'],'candidate_available')
        candidate=self.recorder.save_candidate(record['id'],{'name':'J1 positive 5','segment_id':1})
        self.assertFalse(candidate['auto_applied'])
        self.assertFalse(candidate['physical_approval'])
        self.assertEqual(candidate['source_record_id'],record['id'])
        self.assertIn('input_sha256',candidate)
        evidence=self.recorder.save_motion_evidence(record['id'],{'filename':'J1-top.mp4','view':'top','fps':120,'video_start_s':2,'video_stop_s':5.5,'notes':'original capture time'})
        self.assertEqual(evidence['video_duration_s'],3.5)
        exported=self.recorder.get(record['id'])
        self.assertTrue(exported['motion_candidates'])
        self.assertEqual(exported['motion_evidence']['view'],'top')
        self.assertEqual(self.arm.commands,[])
        self.assertEqual(self.arm.queries,0)
        with self.assertRaises(ValueError):self.recorder.save_candidate(record['id'],{'name':'bad','segment_id':999})
        with self.assertRaises(ValueError):self.recorder.save_motion_evidence(record['id'],{'filename':'x','view':'top','fps':0})


if __name__=='__main__': unittest.main()
