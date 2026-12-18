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
