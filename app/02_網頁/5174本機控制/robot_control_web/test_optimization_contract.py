"""API contracts in a temporary project; every hardware factory raises if touched."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi.testclient import TestClient
from robot_control_web.app import create_app
from robot_control_web.hardware import HardwareManager
from robot_control_web.motion_timing import dynamic_config_path
from robot_control_web.test_initialization_api import FakeStore
from robot_control_web.test_studio import CONFIG_TEXT


class OptimizationContractTest(unittest.TestCase):
    def test_readonly_tools_and_monitor_never_touch_sources_or_open_devices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'project' / 'web' / '5174'
            root.mkdir(parents=True)
            config = dynamic_config_path(root)
            config.parent.mkdir(parents=True)
            data = json.loads(CONFIG_TEXT)
            data['arms']['left']['pick_x_mm'] = 993
            config.write_text(json.dumps(data), encoding='utf-8')
            before = config.read_bytes()
            def forbidden(*args, **kwargs):
                raise AssertionError('read-only tooling must never open a device')
            hardware = HardwareManager(forbidden, lambda: [], arm_factory=forbidden)
            client = TestClient(create_app(store=FakeStore(root/'store'), hardware=hardware, project_root=root))
            files_before = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
            for _ in range(2):
                for path in ['/api/studio/camera-tool/unknown', '/api/studio/camera-tool/item-evidence',
                             '/api/studio/cloud', '/api/dynamic-run/show', '/api/studio/records', '/api/studio/recipe']:
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200, path)
                state = client.get('/api/studio/cloud').json()
                self.assertFalse(state['bridge_active'])
                self.assertIsNone(state['database_ack'])
                self.assertIsNone(state['outbox']['pending'])
                snapshot = client.get('/api/studio/recipe').json()['workstation']
                self.assertEqual(snapshot['arms']['left']['pick_x_mm'], 993)
                self.assertFalse(snapshot['arms']['left']['enabled'])
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual({str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}, files_before)

    def test_confirming_a_source_edit_remains_required_and_preview_cannot_touch_pick_x(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'project' / 'web' / '5174'
            root.mkdir(parents=True)
            config = dynamic_config_path(root)
            config.parent.mkdir(parents=True)
            config.write_text(CONFIG_TEXT, encoding='utf-8')
            before = config.read_bytes()
            client = TestClient(create_app(store=FakeStore(root/'store'), hardware=HardwareManager(lambda *_: None, lambda: []), project_root=root))
            response = client.post('/api/studio/recipe/preview', json={'config':{'arms.left.pick_x_mm':1000}})
            self.assertEqual(response.status_code, 400)
            response = client.post('/api/studio/recipe/apply', json={'confirmed':False, 'token':'invalid'})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(config.read_bytes(), before)

    def test_left_preview_rejects_a_source_updated_after_the_editor_loaded(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'project' / 'web' / '5174'
            root.mkdir(parents=True)
            config = dynamic_config_path(root)
            config.parent.mkdir(parents=True)
            config.write_text(CONFIG_TEXT, encoding='utf-8')
            client = TestClient(create_app(store=FakeStore(root/'store'), hardware=HardwareManager(lambda *_: None, lambda: []), project_root=root))
            old = client.get('/api/arms/left/pick-setup').json()['source_revision']
            updated = json.loads(CONFIG_TEXT)
            updated['arms']['left']['pick_x_mm'] = 993
            config.write_text(json.dumps(updated), encoding='utf-8')
            preserved = config.read_bytes()
            response = client.post('/api/arms/left/pick-setup/preview', json={'source_revision':old, 'pick_x_mm':1000})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(config.read_bytes(), preserved)
