import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from fastapi.testclient import TestClient
from robot_control_web.app import create_app
from robot_control_web.test_model_comparison import Arm, SdkConnectionArm
from robot_control_web.test_initialization_api import FakeHardware, FakeMotion, FakeStore, FakeCameraWindowManager


class ComparisonApiTests(unittest.TestCase):
    def test_initialized_sdk_connection_can_start_and_stop_recording(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            arm=SdkConnectionArm()
            arm.device=SimpleNamespace(serial_device=SimpleNamespace(is_open=True))
            hardware=FakeHardware(arm);hardware.arm=arm
            app=create_app(project_root=root,store=FakeStore(root),hardware=hardware,motion=FakeMotion(),
                initialization=SimpleNamespace(status=lambda:{'initialized':True,'controller_state':'Idle'}),
                camera_window_manager=FakeCameraWindowManager())
            prefix='/api/right-arm/model-comparison'
            with TestClient(app) as client:
                status=client.get('/api/status').json()
                self.assertTrue(status['initialization']['initialized'])
                response=client.post(prefix+'/start',json={'name':'SDK API'})
                self.assertEqual(response.status_code,201,response.text)
                self.assertEqual(client.post(prefix+'/stop').status_code,200)
                self.assertEqual(arm.queries,0)
                self.assertEqual(arm.commands,[])

    def test_record_export_and_rejected_motion_intent_without_hardware_dispatch(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            old=root/'right_arm_web_vertical_workspace.json'
            old.write_text('{"reference":null,"samples":[]}',encoding='utf-8')
            initial=old.read_bytes()
            arm=Arm()
            hardware=FakeHardware(arm)
            hardware.arm=arm
            app=create_app(project_root=root,store=FakeStore(root),hardware=hardware,motion=FakeMotion(),
                initialization=SimpleNamespace(status=lambda:{'initialized':True,'controller_state':'Idle'}),
                camera_window_manager=FakeCameraWindowManager())
            prefix='/api/right-arm/model-comparison'
            with TestClient(app) as client:
                self.assertEqual(client.get(prefix).json()['records'],[])
                response=client.post(prefix+'/start',json={'name':'API test'})
                self.assertEqual(response.status_code,201,response.text)
                record_id=response.json()['id']
                # Invalid existing movement remains rejected and is only logged as intent.
                rejected=client.post('/api/right-arm/joint-target',json={'confirmed':False,'pose':{'J1':10},'speed':20})
                self.assertGreaterEqual(rejected.status_code,400)
                self.assertFalse(client.post(prefix+'/stop').json()['arm_stop_sent'])
                record=client.get(prefix+'/'+record_id).json()
                self.assertTrue(any(e['kind']=='command_response' and e['http_status']>=400 for e in record['events']))
                self.assertEqual(client.get(prefix+'/'+record_id+'/export/json').status_code,200)
                self.assertIn('model_tcp_z_mm',client.get(prefix+'/'+record_id+'/export/csv').text)
                self.assertEqual(client.get(prefix+'/../../wrong').status_code,404)
                self.assertEqual(arm.commands,[])
                self.assertEqual(old.read_bytes(),initial)
            self.assertIsNone(hardware.arm)

    def test_uninitialized_start_has_no_side_effect(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            arm=Arm()
            hardware=FakeHardware(arm)
            app=create_app(project_root=root,store=FakeStore(root),hardware=hardware,motion=FakeMotion(),
                initialization=SimpleNamespace(status=lambda:{'initialized':False}),camera_window_manager=FakeCameraWindowManager())
            with TestClient(app) as client:
                self.assertEqual(client.post('/api/right-arm/model-comparison/start',json={}).status_code,422)
                self.assertEqual(client.post('/api/right-arm/model-comparison/start',content='{"duration_s": NaN}').status_code,422)
                self.assertEqual(hardware.connected_ports,[])
                self.assertEqual(arm.queries,0)
                self.assertEqual(arm.commands,[])

    def test_analysis_endpoints_and_exports_are_offline_and_preserve_candidates(self):
        from robot_control_web.test_motion_analysis import synthetic_record
        import json
        with TemporaryDirectory() as folder:
            root=Path(folder)
            record=synthetic_record();record.update(name='API curve',started_at='2026-10-15',measurements=[])
            directory=root/'robot_control_web'/'data'/'model_comparisons'/record['id']
            directory.mkdir(parents=True)
            (directory/'record.json').write_text(json.dumps(record),encoding='utf-8')
            arm=Arm();hardware=FakeHardware(arm)
            app=create_app(project_root=root,store=FakeStore(root),hardware=hardware,motion=FakeMotion(),
                initialization=SimpleNamespace(status=lambda:{'initialized':False}),camera_window_manager=FakeCameraWindowManager())
            prefix='/api/right-arm/model-comparison/'+record['id']
            with TestClient(app) as client:
                result=client.post(prefix+'/analyze',json={})
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(result.json()['status'],'candidate_available')
                self.assertEqual(client.post(prefix+'/candidates',json={'name':'J1','segment_id':1}).status_code,200)
                self.assertEqual(client.post(prefix+'/video-evidence',json={'filename':'top.mp4','view':'top','fps':120}).status_code,200)
                bundle=client.get(prefix+'/candidate-export').json()
                self.assertEqual(bundle['candidates'][0]['joint'],'J1')
                self.assertEqual(bundle['evidence']['filename'],'top.mp4')
                self.assertFalse(bundle['auto_applied'])
                self.assertEqual(client.post(prefix+'/candidates',json={'name':'bad','segment_id':999}).status_code,422)
                self.assertEqual(arm.queries,0)
                self.assertEqual(arm.commands,[])
                self.assertEqual(hardware.connected_ports,[])

if __name__=='__main__': unittest.main()
