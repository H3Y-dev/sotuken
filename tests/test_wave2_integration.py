"""波2統合（新しいオプション・CLI・A/B 比較）の結合テスト。"""

import json
import math
from contextlib import ExitStack
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import evaluate
import meter_pipeline
import pose_detector
import scale_value_detect
import tools.ab_compare as ab_compare
from tools import eval_front_main


def make_pose_result(*, center=(10.0, 10.0), zero=(15.0, 10.0), full=(10.0, 15.0),
                     tip=(17.07, 17.07), conf=0.9):
    return pose_detector.PoseResult(
        bbox=(0.0, 0.0, 20.0, 20.0),
        score=0.9,
        keypoints={
            'center': (*center, conf),
            'zero_pt': (*zero, conf),
            'full_pt': (*full, conf),
            'needle_tip': (*tip, conf),
        },
    )


class PipelineBase(unittest.TestCase):
    """test_local_pipeline と同じ段階差し替えで read_meter を通す土台。"""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.img = np.zeros((20, 20, 3), dtype=np.uint8)
        self.mocks = {
            '_detect_center': self.stack.enter_context(
                patch('meter_pipeline._detect_center', return_value=((10, 10), 'hough'))),
            'orientation': self.stack.enter_context(
                patch('meter_pipeline.orientation.normalize_orientation',
                      side_effect=lambda img: (img, 0, 0, 0))),
            'clahe': self.stack.enter_context(
                patch('meter_pipeline.tick_detect.apply_clahe', side_effect=lambda img, **kw: img)),
            'ticks': self.stack.enter_context(
                patch('meter_pipeline.tick_detect.detect_scale_ticks', return_value=[])),
            'compute_reading': self.stack.enter_context(
                patch('meter_pipeline.meter_reader.compute_reading',
                      return_value=dict(value=50, ratio=.5, angle_deg=45))),
            'detect_needle': self.stack.enter_context(
                patch('meter_pipeline.meter_reader.detect_needle',
                      return_value=dict(direction=(math.sqrt(.5), math.sqrt(.5)),
                                        angle_tip=math.pi / 4, needle_confidence={}))),
            'bbox': self.stack.enter_context(
                patch('meter_pipeline.vlm_scale_value.detect_meter_bbox', return_value=None)),
        }
        self.scale = dict(zero_pt=(15, 10), full_pt=(10, 15), min_value=0,
                          max_value=100, source='ocr_tick', is_confident=True)
        self.points = [dict(angle=0, value=0, score=.9),
                       dict(angle=math.pi / 2, value=100, score=.9)]
        self.scale_patch = self.stack.enter_context(
            patch('meter_pipeline.scale_value_detect.detect_scale_values',
                  side_effect=self.detect_scale))

    def detect_scale(self, *args, **kwargs):
        if 'numbered_points_out' in kwargs:
            kwargs['numbered_points_out'].update(bound=self.points)
        return self.scale

    def read(self, **kwargs):
        kwargs.setdefault('use_vlm', False)
        return meter_pipeline.read_meter(self.img, **kwargs)


class TestDefaultCompatibility(PipelineBase):
    def test_default_output_has_no_new_keys(self):
        result = self.read()
        for key in ('rectify', 'pose', 'vlm_meta'):
            self.assertNotIn(key, result)

    def test_explicit_defaults_match_existing_call(self):
        plain = self.read()
        explicit = self.read(rectify=False, rectify_oblique=None, edge_recovery=False,
                             pose_model=None, pose_mode='off', vlm_check=False,
                             known_min=None, known_max=None)
        self.assertEqual(plain.keys(), explicit.keys())
        for key in plain:
            if key == 'processed_img':
                self.assertIs(plain[key], explicit[key])
            else:
                self.assertEqual(plain[key], explicit[key])

    def test_invalid_pose_mode_raises(self):
        with self.assertRaises(ValueError):
            self.read(pose_mode='bogus', pose_model='m.onnx')

    def test_needle_and_fallback_require_local_read(self):
        for mode in ('needle', 'fallback'):
            with self.assertRaises(ValueError):
                self.read(pose_mode=mode, pose_model='m.onnx', local_read=False)

    def test_edge_recovery_is_forwarded_without_touching_global(self):
        seen = []
        original = scale_value_detect.ENABLE_MAX_EDGE_RECOVERY

        def spy(*args, **kwargs):
            seen.append(kwargs.get('edge_recovery'))
            return self.scale

        self.scale_patch.side_effect = spy
        self.read(edge_recovery=True)
        self.read(edge_recovery=False)
        self.assertEqual(seen, [True, None])
        self.assertEqual(scale_value_detect.ENABLE_MAX_EDGE_RECOVERY, original)


class TestRectify(PipelineBase):
    def test_rectify_replaces_processed_image_and_records_info(self):
        new_img = np.ones((20, 20, 3), dtype=np.uint8)
        info = {'applied': True, 'reason': 'applied', 'ratio': 1.2,
                'H': [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 'out_size': [20, 20]}
        with patch('meter_pipeline.oblique_rectify.rectify',
                   return_value=(new_img, info)) as rectify:
            result = self.read(rectify=True)
        rectify.assert_called_once()
        self.assertIs(result['processed_img'], new_img)
        self.assertEqual(result['rectify'], info)
        self.mocks['_detect_center'].assert_called_with(new_img)

    def test_rectify_error_is_recorded_and_pipeline_continues(self):
        with patch('meter_pipeline.oblique_rectify.rectify',
                   side_effect=RuntimeError('boom')):
            result = self.read(rectify=True)
        self.assertEqual(result['rectify'], {'applied': False, 'reason': 'error'})
        self.assertEqual(result['stage'], 'ok')

    def test_rectify_oblique_alias_enables_rectify(self):
        new_img = np.ones((20, 20, 3), dtype=np.uint8)
        info = {'applied': True, 'reason': 'applied', 'ratio': 1.2,
                'H': None, 'out_size': [20, 20]}
        with patch('meter_pipeline.oblique_rectify.rectify',
                   return_value=(new_img, info)) as rectify:
            self.read(rectify_oblique=True)
        rectify.assert_called_once()


class TestPose(PipelineBase):
    def test_large_check_disagreement_requires_review_without_changing_value(self):
        baseline = self.read()
        with patch('meter_pipeline.pose_detector.detect',
                   return_value=(make_pose_result(tip=(18.0, 10.0)), 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='check')
        self.assertEqual(result['value'], baseline['value'])
        self.assertFalse(result['scale_confident'])
        self.assertGreater(result['pose']['review_diff_fs'], meter_pipeline.POSE_REVIEW_FS)

    def test_unavailable_pose_does_not_change_confidence(self):
        baseline = self.read()
        with patch('meter_pipeline.pose_detector.detect', return_value=(None, 'no_detection')):
            result = self.read(pose_model='m.onnx', pose_mode='check')
        self.assertEqual(result['scale_confident'], baseline['scale_confident'])
        self.assertNotIn('review_diff_fs', result['pose'])

    def test_review_threshold_and_independent_global_value(self):
        for pose_value, expected in ((65.0, True), (65.01, False)):
            result = {'min_value': 0, 'max_value': 100, 'value': pose_value,
                      'value_global': 50, 'scale_confident': True,
                      'pose': {'used': 'needle'}, 'stage': 'ok'}
            with patch('meter_pipeline.pose_detector.pose_value', return_value=pose_value):
                meter_pipeline._finalize_optional(result, object(), 'needle', None, False, False, None)
            self.assertEqual(result['scale_confident'], expected)
            self.assertEqual(result['value'], pose_value)

    def test_check_mode_does_not_change_values(self):
        baseline = self.read()
        pose = make_pose_result()
        with patch('meter_pipeline.pose_detector.detect',
                   return_value=(pose, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='check')
        for key in ('value', 'min_value', 'max_value', 'read_method', 'stage'):
            self.assertEqual(result[key], baseline[key])
        self.assertEqual(result['pose']['status'], 'ok')
        self.assertEqual(result['pose']['used'], 'none')
        self.assertAlmostEqual(result['pose']['value'], 50.0)
        self.assertTrue(result['pose']['agree'])

    def test_check_mode_prefers_known_range(self):
        pose = make_pose_result()
        with patch('meter_pipeline.pose_detector.detect',
                   return_value=(pose, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='check',
                               known_min=0, known_max=200)
        self.assertAlmostEqual(result['pose']['value'], 100.0)

    def test_needle_mode_swaps_needle_angle(self):
        ticks = [{'angle': i * math.pi / 10,
                  'centroid': (10 + 10 * math.cos(i * math.pi / 10),
                               10 + 10 * math.sin(i * math.pi / 10))}
                 for i in range(5)]
        self.scale = dict(self.scale, ticks=ticks)
        self.points = [dict(angle=0, value=0, score=.9),
                       dict(angle=math.pi / 2, value=100, score=.9)]
        angle = make_pose_result(tip=(18.0, 10.0))
        captured = {}
        real_read_local = meter_pipeline.local_reading.read_local

        def spy(points, needle_angle, **kwargs):
            captured['angle'] = needle_angle
            return real_read_local(points, needle_angle, **kwargs)

        with patch('meter_pipeline.pose_detector.detect', return_value=(angle, 'ok')), \
                patch('meter_pipeline.local_reading.read_local', side_effect=spy):
            result = self.read(pose_model='m.onnx', pose_mode='needle')
        self.assertAlmostEqual(captured['angle'], 0.0)
        # pose の針角度で局所読みした値が、古典針の全体方式値(50)へ差し戻されないこと
        self.assertAlmostEqual(result['value'], 0.0)
        self.assertEqual(result['value_global'], 50)
        self.assertEqual(result['read_method'], 'local')
        self.assertEqual(result['pose']['used'], 'needle')
        self.assertFalse(result['scale_confident'])

    def test_needle_mode_requires_confident_keypoints(self):
        angle = make_pose_result(tip=(18.0, 10.0), conf=0.1)
        with patch('meter_pipeline.pose_detector.detect', return_value=(angle, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='needle')
        self.assertEqual(result['pose']['used'], 'none')

    def test_fallback_recovers_value_from_known_range(self):
        self.scale = None
        self.points = []
        pose = make_pose_result()
        with patch('meter_pipeline.pose_detector.detect', return_value=(pose, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='fallback',
                               known_min=0, known_max=100)
        self.assertEqual(result['stage'], 'ok')
        self.assertAlmostEqual(result['value'], 50.0)
        self.assertEqual(result['read_method'], 'pose')
        self.assertEqual(result['min_value'], 0)
        self.assertEqual(result['max_value'], 100)
        self.assertEqual(result['pose']['used'], 'fallback')
        self.assertFalse(result['scale_confident'])
        self.assertEqual(result['known_range_check']['status'], 'unavailable')

    def test_fallback_replaces_shrunken_range(self):
        pose = make_pose_result()
        with patch('meter_pipeline.pose_detector.detect', return_value=(pose, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='fallback',
                               known_min=0, known_max=150)
        self.assertAlmostEqual(result['value'], 75.0)
        self.assertEqual(result['max_value'], 150)
        self.assertEqual(result['pose']['used'], 'fallback')

    def test_fallback_replaces_expanded_range_and_flags_conflict(self):
        self.scale = dict(self.scale, max_value=200)
        with patch('meter_pipeline.pose_detector.detect', return_value=(make_pose_result(), 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='fallback',
                               known_min=0, known_max=100)
        self.assertAlmostEqual(result['value'], 50)
        self.assertEqual(result['pose']['used'], 'fallback')
        self.assertFalse(result['scale_confident'])
        self.assertEqual(result['known_range_check']['status'], 'conflict')
        self.assertEqual(result['known_range_check']['detected'], [0, 200])

    def test_range_conflict_is_flagged_without_pose(self):
        result = self.read(known_min=0, known_max=200)
        self.assertFalse(result['scale_confident'])
        self.assertEqual(result['max_value'], 100)

    def test_matching_or_invalid_range_does_not_flag(self):
        for bounds in ((0, 100), (100, 0), (None, None)):
            result = self.read(known_min=bounds[0], known_max=bounds[1])
            self.assertTrue(result['scale_confident'])

    def test_check_mode_without_local_pose_does_not_touch_global(self):
        pose = make_pose_result()
        with patch('meter_pipeline.pose_detector.detect', return_value=(pose, 'ok')):
            result = self.read(pose_model='m.onnx', pose_mode='check', local_read=False)
        self.assertEqual(result['value'], 50)
        self.assertEqual(result['stage'], 'ok')
        self.assertEqual(result['pose']['used'], 'none')


class TestVlmCheck(PipelineBase):
    def test_alert_lowers_confidence_without_changing_value(self):
        meta = {'min_value': 0.0, 'max_value': 200.0, 'unit': None,
                'dual_scale': False, 'max_pointer': False}
        with patch('meter_pipeline.vlm_scale_value.read_scale_meta', return_value=meta) as read_meta:
            result = self.read(use_vlm=True, vlm_check=True)
        read_meta.assert_called_once()
        self.assertEqual(result['value'], 50)
        self.assertTrue(result['vlm_meta']['alert'])
        self.assertAlmostEqual(result['vlm_meta']['divergence_fs'], 50.0)
        self.assertFalse(result['scale_confident'])

    def test_no_alert_keeps_confidence(self):
        meta = {'min_value': 0.0, 'max_value': 110.0, 'unit': None,
                'dual_scale': False, 'max_pointer': False}
        with patch('meter_pipeline.vlm_scale_value.read_scale_meta', return_value=meta):
            result = self.read(use_vlm=True, vlm_check=True)
        self.assertFalse(result['vlm_meta']['alert'])
        self.assertTrue(result['scale_confident'])

    def test_unavailable_meta_is_recorded(self):
        with patch('meter_pipeline.vlm_scale_value.read_scale_meta', return_value=None):
            result = self.read(use_vlm=True, vlm_check=True)
        self.assertEqual(result['vlm_meta'], {'status': 'unavailable'})

    def test_zero_span_does_not_crash(self):
        meta = {'min_value': 5.0, 'max_value': 5.0, 'unit': None,
                'dual_scale': False, 'max_pointer': False}
        self.scale = dict(self.scale, min_value=5, max_value=5)
        with patch('meter_pipeline.vlm_scale_value.read_scale_meta', return_value=meta):
            result = self.read(use_vlm=True, vlm_check=True)
        self.assertIsNone(result['vlm_meta']['divergence_fs'])
        self.assertFalse(result['vlm_meta']['alert'])

    def test_vlm_check_ignored_when_vlm_disabled(self):
        with patch('meter_pipeline.vlm_scale_value.read_scale_meta') as read_meta:
            result = self.read(use_vlm=False, vlm_check=True)
        read_meta.assert_not_called()
        self.assertNotIn('vlm_meta', result)


class TestEvaluateEntryForwarding(unittest.TestCase):
    def test_read_options_are_forwarded_and_extra_keys_copied(self):
        entry = {'image': 'a.png', 'true_value': 10.0, 'min_value': 0.0, 'max_value': 100.0}
        fake_result = {
            'stage': 'ok', 'value': 10.0, 'min_value': 0.0, 'max_value': 100.0,
            'n_ticks': 0, 'scale_source': 'ocr_tick', 'center_source': 'hough',
            'rectify': {'applied': False, 'reason': 'below_threshold'},
            'pose': {'status': 'ok', 'used': 'check'},
            'vlm_meta': {'alert': False},
        }
        options = {'edge_recovery': True, 'rectify': True, 'pose_model': 'm.onnx',
                   'pose_mode': 'check', 'vlm_check': True,
                   'known_min': 0.0, 'known_max': 100.0}
        with patch('evaluate.os.path.exists', return_value=True), \
                patch('evaluate.np.fromfile', return_value=np.zeros(10, np.uint8)), \
                patch('evaluate.cv2.imdecode', return_value=np.zeros((10, 10, 3), np.uint8)), \
                patch('evaluate.meter_pipeline.read_meter', return_value=fake_result) as read_meter:
            row = evaluate.evaluate_entry(entry, '.', use_vlm=False,
                                          read_options=options)
        read_meter.assert_called_once()
        self.assertEqual(read_meter.call_args.kwargs['edge_recovery'], True)
        self.assertEqual(read_meter.call_args.kwargs['known_max'], 100.0)
        self.assertEqual(row['rectify']['applied'], False)
        self.assertEqual(row['pose']['status'], 'ok')
        self.assertFalse(row['vlm_meta']['alert'])


class TestEvalFrontDeviceRange(unittest.TestCase):
    def test_use_device_range_passes_known_bounds(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            devices_csv = tmp / "devices.csv"
            devices_csv.write_text(
                "device_id,device_name,kind,unit,min_value,max_value\n"
                "SYN-001,テスト圧力計,synthetic,MPa,0,150\n"
                "JSW-001,企業提供圧力計,real,MPa,0.2,40\n",
                encoding="utf-8",
            )
            syn_gt = tmp / "syn_gt.json"
            syn_gt.write_text(json.dumps([{
                "image": str(tmp / "syn_001.png"),
                "device_id": "SYN-001", "true_value": 10.0,
                "min_value": 0.0, "max_value": 150.0,
                "condition": {"category": "正面"},
            }], ensure_ascii=False), encoding="utf-8")
            real_gt = tmp / "real_gt.json"
            real_gt.write_text(json.dumps([{
                "image": "C:/mock/企業提供_日本製鋼所/sample.jpg",
                "device_id": "JSW-001", "true_value": 10.0,
                "min_value": 0.0, "max_value": 150.0,
            }], ensure_ascii=False), encoding="utf-8")

            fake_row = {'stage': 'ok', 'value': None, 'reference_error': None,
                        'within_tolerance': False}
            with patch('evaluate.evaluate_entry', return_value=dict(fake_row)) as eval_entry:
                rc = eval_front_main.main([
                    "--synthetic-gt", str(syn_gt),
                    "--real-gt", str(real_gt),
                    "--devices-csv", str(devices_csv),
                    "--evaluate", "--no-vlm", "--use-device-range",
                ])
        passed = [call.kwargs['read_options'] for call in eval_entry.call_args_list]
        self.assertEqual(len(passed), 2)
        self.assertEqual((passed[0]['known_min'], passed[0]['known_max']), (0.0, 150.0))
        self.assertEqual((passed[1]['known_min'], passed[1]['known_max']), (0.2, 40.0))
        self.assertIn(rc, (0, 1))

    def test_limit_and_only_failed_from(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            devices_csv = tmp / "devices.csv"
            devices_csv.write_text("device_id,device_name,min_value,max_value\n",
                                   encoding="utf-8")
            syn_gt = tmp / "syn_gt.json"
            entries = [{
                "image": f"img{i}.png", "device_id": f"SYN-{i}",
                "true_value": 1.0, "min_value": 0.0, "max_value": 100.0,
                "condition": {"category": "正面"},
            } for i in range(3)]
            syn_gt.write_text(json.dumps(entries), encoding="utf-8")
            report = tmp / "r.json"
            report.write_text(json.dumps({"rows": [
                {"image": "img0.png", "within_tolerance": True},
                {"image": "img1.png", "within_tolerance": False},
                {"image": "img2.png", "within_tolerance": False},
            ]}), encoding="utf-8")
            real_gt = tmp / "real.json"
            real_gt.write_text("[]", encoding="utf-8")
            fake_row = {'stage': 'ok', 'value': None, 'reference_error': None,
                        'within_tolerance': False}
            with patch('evaluate.evaluate_entry', return_value=dict(fake_row)) as eval_entry:
                eval_front_main.main([
                    "--synthetic-gt", str(syn_gt),
                    "--real-gt", str(real_gt),
                    "--devices-csv", str(devices_csv),
                    "--evaluate", "--no-vlm",
                    "--only-failed-from", str(report), "--limit", "1",
                ])
        self.assertEqual(eval_entry.call_count, 1)
        self.assertEqual(eval_entry.call_args.args[0]["image"], "img1.png")


class TestAbCompare(unittest.TestCase):
    def _write(self, path, payload):
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_results_format_counts_regressions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            a = tmp / "a.json"
            b = tmp / "b.json"
            self._write(a, {"results": [
                {"image": "i1.png", "value": 90.0, "reference_error": 5.0, "within_tolerance": False},
                {"image": "i2.png", "value": 99.0, "reference_error": 1.0, "within_tolerance": True},
            ]})
            self._write(b, {"results": [
                {"image": "i1.png", "value": 99.5, "reference_error": 0.5, "within_tolerance": True},
                {"image": "i2.png", "value": 97.0, "reference_error": 3.0, "within_tolerance": False},
            ]})
            out = StringIO()
            with patch('sys.stdout', out):
                rc = ab_compare.main([str(a), str(b)])
        self.assertEqual(rc, 1)
        text = out.getvalue()
        self.assertIn("改善 1", text)
        self.assertIn("悪化 1", text)

    def test_rows_format_and_no_regression_returns_zero(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            a = tmp / "a.json"
            b = tmp / "b.json"
            self._write(a, {"rows": [
                {"image": "i1.png", "value": 90.0, "reference_error": 5.0, "within_tolerance": False},
            ]})
            self._write(b, {"rows": [
                {"image": "i1.png", "value": 99.5, "reference_error": 0.5, "within_tolerance": True},
            ]})
            with patch('sys.stdout', StringIO()):
                rc = ab_compare.main([str(a), str(b)])
        self.assertEqual(rc, 0)

    def test_gt_category_breakdown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            a = tmp / "a.json"
            b = tmp / "b.json"
            gt = tmp / "gt.json"
            self._write(a, {"results": [
                {"image": "i1.png", "reference_error": 6.0, "within_tolerance": False},
            ]})
            self._write(b, {"results": [
                {"image": "i1.png", "reference_error": 1.0, "within_tolerance": True},
            ]})
            self._write(gt, [{"image": "i1.png", "condition": {"category": "斜め"}}])
            out = StringIO()
            with patch('sys.stdout', out):
                rc = ab_compare.main([str(a), str(b), "--gt", str(gt)])
        self.assertEqual(rc, 0)
        self.assertIn("斜め", out.getvalue())


if __name__ == '__main__':
    unittest.main()
