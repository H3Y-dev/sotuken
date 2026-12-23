import unittest
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from manager.ingest import registered_range
from manager.pipeline_caller import execute_pipeline
from manager.record import judge_status
from manager.watcher import FolderWatcher


class RegistryRangeTests(unittest.TestCase):
    def test_sidecar_id_uses_registry_and_not_sidecar_truth(self):
        sidecar = SimpleNamespace(device_id='DEVICE-1', device_id_issue=None,
                                  device_id_source='manual', scale_min=10, scale_max=20)
        with patch('manager.ingest.get_device', return_value={'min_value': -1, 'max_value': 5}) as get, \
             patch('manager.ingest.read_device_qr') as qr:
            self.assertEqual(registered_range(object(), 'image.png', sidecar), (-1, 5))
        get.assert_called_once_with(unittest.mock.ANY, 'DEVICE-1')
        qr.assert_not_called()

    def test_qr_and_invalid_registry(self):
        with patch('manager.ingest.read_device_qr', return_value=SimpleNamespace(status='found', device_id='DEVICE-2')), \
             patch('manager.ingest.get_device', return_value={'min_value': 1, 'max_value': float('nan')}):
            self.assertIsNone(registered_range(object(), 'image.png', None))
        self.assertIsNone(registered_range(None, 'image.png', None))

    def test_registered_range_and_pose_passed_to_reader(self):
        with patch('manager.pipeline_caller.os.path.exists', return_value=True), \
             patch('manager.pipeline_caller.np.fromfile', return_value=np.zeros(1, dtype=np.uint8)), \
             patch('manager.pipeline_caller.cv2.imdecode', return_value=np.zeros((2, 2, 3), dtype=np.uint8)), \
             patch('manager.pipeline_caller.meter_pipeline.read_meter', return_value={'stage': 'ok'}) as read:
            execute_pipeline('image.png', known_min=0, known_max=100, pose_model='pose.onnx')
        self.assertEqual(read.call_args.kwargs, {'use_vlm': False, 'known_min': 0,
                                                'known_max': 100, 'pose_model': 'pose.onnx',
                                                'pose_mode': 'fallback'})

    def test_conflict_requires_review(self):
        self.assertEqual(judge_status({'stage': 'ok', 'value': 42, 'scale_confident': False}), 'low_confidence')

    def test_environment_pose_is_opt_in_and_works_without_registry(self):
        with patch('manager.pipeline_caller.os.path.exists', return_value=True), \
             patch('manager.pipeline_caller.np.fromfile', return_value=np.zeros(1, dtype=np.uint8)), \
             patch('manager.pipeline_caller.cv2.imdecode', return_value=np.zeros((2, 2, 3), dtype=np.uint8)), \
             patch('manager.pipeline_caller.meter_pipeline.read_meter', return_value={'stage': 'ok'}) as read:
            with patch.dict(os.environ, {'METER_POSE_MODEL': 'model.onnx'}):
                execute_pipeline('image.png')
                self.assertEqual(read.call_args.kwargs, {'use_vlm': False, 'pose_model': 'model.onnx', 'pose_mode': 'check'})
                execute_pipeline('image.png', known_min=0, known_max=100)
                self.assertEqual(read.call_args.kwargs, {'use_vlm': False, 'known_min': 0, 'known_max': 100,
                                                        'pose_model': 'model.onnx', 'pose_mode': 'fallback'})
                execute_pipeline('image.png', pose_model='explicit.onnx')
                self.assertEqual(read.call_args.kwargs['pose_model'], 'explicit.onnx')
            with patch.dict(os.environ, {}, clear=True):
                with patch('manager.pipeline_caller.os.path.isfile', return_value=False):
                    execute_pipeline('image.png')
                self.assertEqual(read.call_args.kwargs, {'use_vlm': False})
                with patch('manager.pipeline_caller.os.path.isfile', return_value=True):
                    execute_pipeline('image.png')
                self.assertTrue(read.call_args.kwargs['pose_model'].endswith('gauge_pose.onnx'))

    def test_watcher_passes_sidecar_to_pipeline_runner_for_existing_and_new(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [os.path.join(directory, name) for name in ('a.png', 'b.png')]
            for path in paths:
                with open(path, 'wb') as f:
                    f.write(b'image')
            metadata = SimpleNamespace(device_id='DEVICE-1')
            seen = []
            watcher = FolderWatcher(directory, auto_run_pipeline=True,
                                    pipeline_runner=lambda path, sidecar: seen.append((path, sidecar)) or {})
            with patch('manager.watcher.load_sidecar', return_value=metadata):
                watcher._handle_detected_image(paths[0])
                watcher.scan_existing()
            self.assertEqual([item[0] for item in seen], paths)
            self.assertTrue(all(item[1] is metadata for item in seen))


if __name__ == '__main__':
    unittest.main()
