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


if __name__ == '__main__':
    unittest.main()
