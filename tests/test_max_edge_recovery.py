import math
import unittest
from unittest.mock import patch

import numpy as np

import scale_value_detect


def _polar(angle, radius):
    return radius * math.cos(angle), radius * math.sin(angle)


def _number(value, angle, radius=100.0):
    x, y = _polar(angle, radius)
    return {'value': float(value), 'x': x, 'y': y, 'score': 0.9}


def _tick(angle, radius=80.0):
    x, y = _polar(angle, radius)
    return {'angle': angle, 'centroid': (x, y), 'line_angle': angle,
            'length': 0.0, 'is_major': True}


class MaxEdgeRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.center = (0.0, 0.0)
        self.ticks = [_tick(0.0), _tick(1.0), _tick(1.6)]
        self.numbers = [_number(0, 0.0), _number(50, 1.0),
                        _number(108, 1.6), _number(150, 3.0)]

    def test_recovers_unbound_max_label(self):
        recovered = scale_value_detect.recover_max_edge_tick(
            self.numbers, self.ticks, self.center)
        self.assertEqual(len(recovered), 4)
        added = [t for t in recovered if t.get('recovered') == 'max_edge']
        self.assertEqual(len(added), 1)
        self.assertAlmostEqual(added[0]['angle'], 3.0)
        self.assertTrue(added[0]['synthetic'])
        self.assertAlmostEqual(added[0]['centroid'][0], 80 * math.cos(3.0))
        self.assertAlmostEqual(added[0]['centroid'][1], 80 * math.sin(3.0))

    def test_does_not_recover_label_off_ring(self):
        numbers = [_number(0, 0.0), _number(50, 1.0),
                   _number(108, 1.6), _number(150, 3.0, radius=150.0)]
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, self.ticks, self.center)
        self.assertIs(recovered, self.ticks)

    def test_does_not_recover_when_two_candidates(self):
        numbers = self.numbers + [_number(200, 4.0)]
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, self.ticks, self.center)
        self.assertIs(recovered, self.ticks)

    def test_does_not_recover_when_angle_differs_from_prediction(self):
        numbers = [_number(0, 0.0), _number(50, 1.0),
                   _number(108, 1.6), _number(150, 4.0)]
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, self.ticks, self.center)
        self.assertIs(recovered, self.ticks)

    def test_recovers_unbound_max_label_ccw(self):
        ticks = [_tick(0.0), _tick(-1.0), _tick(-1.6)]
        numbers = [_number(0, 0.0), _number(50, -1.0),
                   _number(108, -1.6), _number(150, -3.0)]
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, ticks, self.center)
        self.assertEqual(len(recovered), 4)
        added = [t for t in recovered if t.get('recovered') == 'max_edge']
        self.assertEqual(len(added), 1)
        self.assertAlmostEqual(added[0]['angle'], -3.0)
        self.assertTrue(added[0]['synthetic'])

    def test_disabled_by_default_and_not_called(self):
        self.assertFalse(scale_value_detect.ENABLE_MAX_EDGE_RECOVERY)
        img = np.zeros((10, 10, 3), dtype=np.uint8)
        with patch('scale_value_detect.refine_major_ticks_from_numbers',
                   side_effect=lambda numbers, ticks, center, **kw: ticks), \
                patch('scale_value_detect.extend_ticks_to_numbers',
                      side_effect=lambda numbers, ticks, center, **kw: ticks), \
                patch('scale_value_detect.bind_numbers_to_ticks', return_value=[]), \
                patch('scale_value_detect.determine_min_max', return_value=None), \
                patch('scale_value_detect.recover_max_edge_tick',
                      side_effect=AssertionError('must not be called')) as recover:
            scale_value_detect._run_ocr_tick(
                img, self.ticks, self.center, 12.0, 3, numbers=self.numbers)
            recover.assert_not_called()

    def test_called_when_enabled(self):
        img = np.zeros((10, 10, 3), dtype=np.uint8)
        original = scale_value_detect.ENABLE_MAX_EDGE_RECOVERY
        scale_value_detect.ENABLE_MAX_EDGE_RECOVERY = True
        try:
            with patch('scale_value_detect.refine_major_ticks_from_numbers',
                       side_effect=lambda numbers, ticks, center, **kw: ticks), \
                    patch('scale_value_detect.extend_ticks_to_numbers',
                          side_effect=lambda numbers, ticks, center, **kw: ticks), \
                    patch('scale_value_detect.bind_numbers_to_ticks', return_value=[]), \
                    patch('scale_value_detect.determine_min_max', return_value=None), \
                    patch('scale_value_detect.recover_max_edge_tick',
                          side_effect=lambda numbers, ticks, center, **kw: ticks) as recover:
                scale_value_detect._run_ocr_tick(
                    img, self.ticks, self.center, 12.0, 3, numbers=self.numbers)
                recover.assert_called_once()
        finally:
            scale_value_detect.ENABLE_MAX_EDGE_RECOVERY = original

    def test_recovers_known_max_via_ocr_interpolation_when_zero_tick_shifted(self):
        """0のtickがずれて外挿12度ガードに落ちても、known_max一致ならOCR内挿照合で救済する。"""
        # 0のOCR角=146°、tick=156.2°（約10°ずれ）、50=227.4°、108=315.1°、150=44.1°(404.1°)
        ticks = [
            _tick(math.radians(156.2)),
            _tick(math.radians(227.2)),
            _tick(math.radians(316.0)),
        ]
        numbers = [
            _number(0, math.radians(146.0)),
            _number(50, math.radians(227.4)),
            _number(108, math.radians(315.1)),
            _number(150, math.radians(44.1)),
        ]
        # known範囲なしでは従来どおり外挿ガードで弾かれる
        no_known = scale_value_detect.recover_max_edge_tick(numbers, ticks, self.center)
        self.assertIs(no_known, ticks)

        # known_min=0, known_max=150 を渡すとOCR内挿で150が救済される
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, ticks, self.center, known_min=0.0, known_max=150.0)
        added = [t for t in recovered if t.get('recovered') == 'max_edge_known']
        self.assertEqual(len(added), 1)
        self.assertAlmostEqual(added[0]['angle'], math.radians(44.1), places=4)

    def test_recovers_nonzero_known_min_range(self):
        """非ゼロ起点（-10/10/30→150）では origin=0 だと失敗し、known_min 基準でのみ上限を回復できる。"""
        ticks = [_tick(0.0), _tick(0.5), _tick(1.0)]
        numbers = [
            _number(-10, 0.0), _number(10, 0.5),
            _number(30, 1.0), _number(150, 4.0),
        ]
        # known なしでは 0起点の20倍数判定で弾かれる
        no_known = scale_value_detect.recover_max_edge_tick(numbers, ticks, self.center)
        self.assertIs(no_known, ticks)

        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, ticks, self.center, known_min=-10.0, known_max=150.0)
        added = [t for t in recovered if t.get('recovered') in ('max_edge', 'max_edge_known')]
        self.assertEqual(len(added), 1)
        expected_angle = math.atan2(math.sin(4.0), math.cos(4.0))
        self.assertAlmostEqual(added[0]['angle'], expected_angle, places=4)

    def test_run_ocr_tick_filters_off_step_misread_when_known_max_rescued(self):
        """max_edge_known 救済時は刻みに整合しない誤読(108)を校正点から除外する。"""
        img = np.zeros((10, 10, 3), dtype=np.uint8)
        ticks = [
            _tick(math.radians(156.2)),
            _tick(math.radians(227.2)),
            _tick(math.radians(316.0)),
        ]
        numbers = [
            _number(0, math.radians(146.0)),
            _number(50, math.radians(227.4)),
            _number(108, math.radians(315.1)),
            _number(150, math.radians(44.1)),
        ]
        captured_bound = []

        def fake_determine(bound, **kw):
            captured_bound.append([b['value'] for b in bound])
            return None

        with patch('scale_value_detect.refine_major_ticks_from_numbers',
                   side_effect=lambda nums, ts, c, **kw: ts), \
                patch('scale_value_detect.extend_ticks_to_numbers',
                      side_effect=lambda nums, ts, c, **kw: ts), \
                patch('scale_value_detect.determine_min_max', side_effect=fake_determine):
            scale_value_detect._run_ocr_tick(
                img, ticks, self.center, 12.0, 3, numbers=numbers,
                edge_recovery=True, known_min=0.0, known_max=150.0)
        self.assertEqual([sorted(vals) for vals in captured_bound], [[0.0, 50.0, 150.0]])

    def test_does_not_recover_when_known_max_differs_from_candidate(self):
        """0のtickがずれた状態で候補が known_max と一致しない場合は救済しない。"""
        ticks = [
            _tick(math.radians(156.2)),
            _tick(math.radians(227.2)),
            _tick(math.radians(316.0)),
        ]
        numbers = [
            _number(0, math.radians(146.0)),
            _number(50, math.radians(227.4)),
            _number(108, math.radians(315.1)),
            _number(150, math.radians(44.1)),
        ]
        recovered = scale_value_detect.recover_max_edge_tick(
            numbers, ticks, self.center, known_min=0.0, known_max=200.0)
        self.assertIs(recovered, ticks)


if __name__ == '__main__':
    unittest.main()
