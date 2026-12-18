import unittest

from scale_value_detect import _correct_fullscale_digit_confusion


def pairs(*values):
    return [{'value': v} for v in values]


class TestFullscaleDigitConfusion(unittest.TestCase):

    def test_eight_read_for_zero_is_corrected(self):
        # 気密試験_昇圧後（JSW実写）: 0, 50, 100 を 0, 50, 108 と読んだ例
        self.assertEqual(100.0, _correct_fullscale_digit_confusion(pairs(0, 50, 108), 108))

    def test_plausible_fullscale_is_left_alone(self):
        self.assertIsNone(_correct_fullscale_digit_confusion(pairs(0, 50, 100), 100))

    def test_needs_two_other_values_for_spacing(self):
        self.assertIsNone(_correct_fullscale_digit_confusion(pairs(0, 108), 108))

    def test_correction_must_keep_equal_spacing(self):
        self.assertIsNone(_correct_fullscale_digit_confusion(pairs(0, 40, 80, 168), 168))
        self.assertIsNone(_correct_fullscale_digit_confusion(pairs(0, 30, 58), 58))


if __name__ == '__main__':
    unittest.main()


import math

from scale_value_detect import determine_min_max


def _scale(values, deg_per_value, tick_degs):
    def pt(deg):
        a = math.radians(deg)
        return (100 + 50 * math.cos(a), 100 + 50 * math.sin(a))
    ticks = [{'angle': math.radians(d) % (2 * math.pi), 'is_major': True, 'centroid': pt(d)}
             for d in tick_degs]
    bound = []
    for v in values:
        d = v * deg_per_value
        bound.append({'value': float(v), 'angle': math.radians(d) % (2 * math.pi),
                      'tick': {'centroid': pt(d)}})
    return bound, ticks


class TestMaxTickExtension(unittest.TestCase):

    def test_missing_max_labels_are_extended_on_existing_ticks(self):
        # 0〜60（270°）の計器で 50・60 の数字を読み落とした例（t60_v71_var2）
        bound, ticks = _scale([0, 10, 20, 30, 40], 4.5, range(0, 271, 45))
        result = determine_min_max(bound, ticks=ticks)
        self.assertEqual(60.0, result['max_value'])

    def test_extension_stops_before_wrapping_past_300_degrees(self):
        # 0〜150（255°）の計器で、340°の別の目盛りを200と取り違えない（掃引角の上限）
        bound, ticks = _scale([0, 50, 100, 150], 1.7, [0, 85, 170, 255, 340])
        result = determine_min_max(bound, ticks=ticks)
        self.assertEqual(150.0, result['max_value'])
