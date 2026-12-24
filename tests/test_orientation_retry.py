"""向きの判定を誤ったときの読み直し（meter_pipeline.read_meter）の単体テスト。

2026-12-16: 記録ID24で盤面が上下逆のまま処理され、最大値が150→100、針が弧の
外に出て0.0へ丸められた。値が目盛り範囲の端に張り付いたときは、別の向きでも
読んで良い方を採る。
"""
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import meter_pipeline


def _result(**overrides):
    base = dict(stage='ok', value=20.0, min_value=0.0, max_value=100.0,
                orientation_angle=0, ratio=0.2, processed_img=None, error=None)
    base.update(overrides)
    return base


class ReadQualityTest(unittest.TestCase):
    def test_value_position_uses_scale_range(self):
        self.assertAlmostEqual(
            meter_pipeline._value_position(_result(value=20.0, max_value=100.0)), 0.2)
        self.assertAlmostEqual(
            meter_pipeline._value_position(_result(value=20.0, max_value=150.0)),
            20.0 / 150.0)

    def test_position_is_unknown_without_range(self):
        self.assertIsNone(meter_pipeline._value_position(_result(min_value=None)))
        self.assertIsNone(meter_pipeline._value_position(_result(value=None)))

    def test_read_at_scale_end_is_suspicious(self):
        self.assertTrue(meter_pipeline._value_needs_orientation_recheck(
            _result(value=0.5, max_value=100.0)))
        self.assertTrue(meter_pipeline._value_needs_orientation_recheck(
            _result(value=99.9, max_value=100.0)))
        self.assertFalse(meter_pipeline._value_needs_orientation_recheck(
            _result(value=20.0, max_value=100.0)))

    def test_failed_read_is_suspicious(self):
        self.assertTrue(meter_pipeline._value_needs_orientation_recheck(
            dict(stage='needle', value=None, min_value=None, max_value=None)))


class OrientationRetryTest(unittest.TestCase):
    def setUp(self):
        self.img = np.zeros((20, 20, 3), dtype=np.uint8)

    def test_retries_and_adopts_better_orientation(self):
        """0へ丸められた結果は、別の向きで読み直した結果に差し替える。"""
        first = _result(value=0.5, max_value=100.0, orientation_angle=180,
                        orientation_counts={0: 6, 90: 1, 180: 9, 270: 2})
        second = _result(value=20.6, max_value=150.0, orientation_angle=0)
        with patch('meter_pipeline._read_meter_once',
                   side_effect=[first, second]) as read:
            result = meter_pipeline.read_meter(self.img, use_vlm=False)

        self.assertEqual(result['value'], 20.6)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args.kwargs['forced_orientation'], 0)
        self.assertEqual(result['orientation_retry'], {'from': 180, 'to': 0})

    def test_keeps_first_result_when_retry_is_worse(self):
        first = _result(value=0.5, max_value=100.0, orientation_angle=180)
        second = _result(value=0.2, max_value=100.0, orientation_angle=0)
        with patch('meter_pipeline._read_meter_once',
                   side_effect=[first, second]):
            result = meter_pipeline.read_meter(self.img, use_vlm=False)

        self.assertEqual(result['value'], 0.5)
        self.assertNotIn('orientation_retry', result)

    def test_does_not_retry_upright_image(self):
        first = _result(value=0.0, max_value=100.0, orientation_angle=0)
        with patch('meter_pipeline._read_meter_once', return_value=first) as read:
            result = meter_pipeline.read_meter(self.img, use_vlm=False)

        self.assertEqual(read.call_count, 1)
        self.assertEqual(result['value'], 0.0)

    def test_does_not_retry_mid_scale_reading(self):
        first = _result(value=47.0, max_value=100.0, orientation_angle=180)
        with patch('meter_pipeline._read_meter_once', return_value=first) as read:
            result = meter_pipeline.read_meter(self.img, use_vlm=False)

        self.assertEqual(read.call_count, 1)
        self.assertEqual(result['value'], 47.0)


if __name__ == "__main__":
    unittest.main()
