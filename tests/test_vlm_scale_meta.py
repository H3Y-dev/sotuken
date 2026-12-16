"""vlm_scale_value の役割限定メタ情報取得・範囲乖離判定の単体テスト。"""
import math
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import vlm_scale_value


def _make_fake_ollama(reply_text=None, side_effect=None):
    captured = []

    def chat(**kwargs):
        captured.append(kwargs)
        if side_effect is not None:
            raise side_effect
        return SimpleNamespace(message=SimpleNamespace(content=reply_text))

    module = types.ModuleType('ollama')
    module.chat = chat
    return module, captured


class TestReadScaleMeta(unittest.TestCase):

    def setUp(self):
        self.img = np.zeros((120, 160, 3), dtype=np.uint8)

    def test_valid_json_and_deterministic_options(self):
        fake_ollama, captured = _make_fake_ollama(
            '{"min_value": 0, "max_value": 150, "unit": "MPa", '
            '"dual_scale": false, "max_pointer": true}'
        )
        with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
            meta = vlm_scale_value.read_scale_meta(self.img)

        self.assertEqual(
            meta,
            {
                'min_value': 0.0,
                'max_value': 150.0,
                'unit': 'MPa',
                'dual_scale': False,
                'max_pointer': True,
            },
        )
        self.assertIs(type(meta['min_value']), float)
        self.assertIs(type(meta['max_value']), float)
        self.assertIs(type(meta['dual_scale']), bool)
        self.assertIs(type(meta['max_pointer']), bool)

        self.assertEqual(len(captured), 1)
        call_kwargs = captured[0]
        self.assertEqual(call_kwargs['model'], vlm_scale_value.MODEL_NAME)
        self.assertFalse(call_kwargs['think'])
        self.assertEqual(call_kwargs['options']['temperature'], 0)
        self.assertEqual(call_kwargs['options']['seed'], 42)
        self.assertEqual(call_kwargs['options'], vlm_scale_value.VLM_OPTIONS)

    def test_null_unit_negative_range_and_large_image(self):
        large_img = np.zeros((800, 1000, 3), dtype=np.uint8)
        fake_ollama, _ = _make_fake_ollama(
            '```json\n'
            '{"min_value": -20.5, "max_value": 120.5, "unit": null, '
            '"dual_scale": true, "max_pointer": false}\n'
            '```'
        )
        with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
            meta = vlm_scale_value.read_scale_meta(large_img)

        self.assertEqual(
            meta,
            {
                'min_value': -20.5,
                'max_value': 120.5,
                'unit': None,
                'dual_scale': True,
                'max_pointer': False,
            },
        )

    def test_whitespace_unit_becomes_none(self):
        fake_ollama, _ = _make_fake_ollama(
            '{"min_value": 0, "max_value": 1.6, "unit": "   ", '
            '"dual_scale": false, "max_pointer": false}'
        )
        with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
            meta = vlm_scale_value.read_scale_meta(self.img)

        self.assertIsNotNone(meta)
        self.assertIsNone(meta['unit'])

    def test_rejects_bool_in_numeric_fields(self):
        for payload in (
            '{"min_value": true, "max_value": 100, "unit": "kPa", "dual_scale": false, "max_pointer": false}',
            '{"min_value": 0, "max_value": false, "unit": "kPa", "dual_scale": false, "max_pointer": false}',
        ):
            fake_ollama, _ = _make_fake_ollama(payload)
            with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
                self.assertIsNone(vlm_scale_value.read_scale_meta(self.img), payload)

    def test_rejects_string_false_and_int_in_bool_fields(self):
        for payload in (
            '{"min_value": 0, "max_value": 100, "unit": "kPa", "dual_scale": "false", "max_pointer": false}',
            '{"min_value": 0, "max_value": 100, "unit": "kPa", "dual_scale": false, "max_pointer": "true"}',
            '{"min_value": 0, "max_value": 100, "unit": "kPa", "dual_scale": 0, "max_pointer": false}',
            '{"min_value": 0, "max_value": 100, "unit": "kPa", "dual_scale": false, "max_pointer": 1}',
        ):
            fake_ollama, _ = _make_fake_ollama(payload)
            with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
                self.assertIsNone(vlm_scale_value.read_scale_meta(self.img), payload)

    def test_rejects_string_numbers_non_string_unit_and_equal_min_max(self):
        for payload in (
            '{"min_value": "0", "max_value": 100, "unit": "kPa", "dual_scale": false, "max_pointer": false}',
            '{"min_value": 0, "max_value": "100", "unit": "kPa", "dual_scale": false, "max_pointer": false}',
            '{"min_value": 0, "max_value": 100, "unit": 123, "dual_scale": false, "max_pointer": false}',
            '{"min_value": 0, "max_value": 100, "unit": true, "dual_scale": false, "max_pointer": false}',
            '{"min_value": 50, "max_value": 50, "unit": "kPa", "dual_scale": false, "max_pointer": false}',
        ):
            fake_ollama, _ = _make_fake_ollama(payload)
            with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
                self.assertIsNone(vlm_scale_value.read_scale_meta(self.img), payload)

    def test_rejects_malformed_json_and_missing_keys(self):
        for payload in (
            'not json at all',
            '{"min_value": 0, "max_value": ',
            '{"min_value": 0, "max_value": 100, "unit": "MPa", "dual_scale": false}',
            '[1, 2, 3]',
        ):
            fake_ollama, _ = _make_fake_ollama(payload)
            with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
                self.assertIsNone(vlm_scale_value.read_scale_meta(self.img), payload)

    def test_connection_failure_and_timeout_return_none_safely(self):
        for err in (ConnectionError('connection refused'), TimeoutError('timed out')):
            fake_ollama, captured = _make_fake_ollama(side_effect=err)
            with mock.patch.dict(sys.modules, {'ollama': fake_ollama}):
                with mock.patch('vlm_scale_value.time.sleep') as sleep_mock:
                    meta = vlm_scale_value.read_scale_meta(self.img)
            self.assertIsNone(meta)
            self.assertEqual(len(captured), 2)
            sleep_mock.assert_called_once()

    def test_none_or_empty_image_returns_none(self):
        self.assertIsNone(vlm_scale_value.read_scale_meta(None))
        self.assertIsNone(vlm_scale_value.read_scale_meta(np.empty((0, 0, 3), dtype=np.uint8)))


class TestRangeDivergenceFs(unittest.TestCase):

    def test_identical_ranges_have_zero_divergence(self):
        diff = vlm_scale_value.range_divergence_fs(0.5, 0.0, 100.0, 0.0, 100.0)
        self.assertEqual(diff, 0.0)

    def test_threshold_15_fs_detection(self):
        at_threshold = vlm_scale_value.range_divergence_fs(0.3, 0.0, 100.0, 0.0, 150.0)
        self.assertAlmostEqual(at_threshold, 15.0)
        self.assertGreaterEqual(at_threshold, vlm_scale_value.DIVERGENCE_ALERT_FS)

        below_threshold = vlm_scale_value.range_divergence_fs(0.29, 0.0, 100.0, 0.0, 150.0)
        self.assertAlmostEqual(below_threshold, 14.5)
        self.assertLess(below_threshold, vlm_scale_value.DIVERGENCE_ALERT_FS)

        jsw_like = vlm_scale_value.range_divergence_fs(0.5, 0.0, 108.0, 0.0, 150.0)
        self.assertAlmostEqual(jsw_like, abs(54.0 - 75.0) / 108.0 * 100.0)
        self.assertGreaterEqual(jsw_like, vlm_scale_value.DIVERGENCE_ALERT_FS)

    def test_negative_min_scale(self):
        diff = vlm_scale_value.range_divergence_fs(0.5, -20.0, 120.0, 0.0, 120.0)
        self.assertAlmostEqual(diff, abs(50.0 - 60.0) / 140.0 * 100.0)

    def test_zero_division_and_none_guards(self):
        self.assertIsNone(vlm_scale_value.range_divergence_fs(None, 0.0, 100.0, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, None, 100.0, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, None, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, 100.0, None, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, 100.0, 0.0, None))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 50.0, 50.0, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, 100.0, 50.0, 50.0))

    def test_rejects_bool_and_non_finite_inputs(self):
        self.assertIsNone(vlm_scale_value.range_divergence_fs(True, 0.0, 100.0, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, False, 100.0, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, math.nan, 0.0, 150.0))
        self.assertIsNone(vlm_scale_value.range_divergence_fs(0.5, 0.0, 100.0, 0.0, math.inf))


if __name__ == '__main__':
    unittest.main()
