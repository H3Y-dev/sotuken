import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from oblique_rectify import fit_rim_ellipse, rectify


WHITE = 255
BLACK = 0


def _dial_image(size=400, radius=150, thickness=6, tick_count=36):
    img = np.full((size, size, 3), WHITE, dtype=np.uint8)
    center = (size // 2, size // 2)
    cv2.circle(img, center, radius, (BLACK, BLACK, BLACK), thickness)
    for i in range(tick_count):
        angle = 2.0 * np.pi * i / tick_count
        inner = radius - 22
        outer = radius - 8
        p1 = (int(round(center[0] + inner * np.cos(angle))),
              int(round(center[1] + inner * np.sin(angle))))
        p2 = (int(round(center[0] + outer * np.cos(angle))),
              int(round(center[1] + outer * np.sin(angle))))
        cv2.line(img, p1, p2, (BLACK, BLACK, BLACK), 2)
    return img


def _ellipse_image(major, minor, angle_deg, size=460, thickness=5):
    img = np.full((size, size, 3), WHITE, dtype=np.uint8)
    center = (size // 2, size // 2)
    cv2.ellipse(img, center, (major, minor), angle_deg, 0, 360,
                (BLACK, BLACK, BLACK), thickness)
    return img


def _shrunk_dial(scale_x=1.15):
    base = _dial_image()
    height, width = base.shape[:2]
    new_width = int(round(width / scale_x))
    return cv2.resize(base, (new_width, height), interpolation=cv2.INTER_LINEAR)


def _center_circle_with_offset_shadow(size=700, radius=130,
                                      shadow_axes=(145, 125),
                                      shadow_center=(550, 550)):
    img = np.full((size, size, 3), WHITE, dtype=np.uint8)
    cv2.ellipse(img, shadow_center, shadow_axes, 0, 0, 360,
                (BLACK, BLACK, BLACK), 5)
    center = (size // 2, size // 2)
    cv2.circle(img, center, radius, (BLACK, BLACK, BLACK), 6)
    for i in range(36):
        angle = 2.0 * np.pi * i / 36
        inner = radius - 22
        outer = radius - 8
        p1 = (int(round(center[0] + inner * np.cos(angle))),
              int(round(center[1] + inner * np.sin(angle))))
        p2 = (int(round(center[0] + outer * np.cos(angle))),
              int(round(center[1] + outer * np.sin(angle))))
        cv2.line(img, p1, p2, (BLACK, BLACK, BLACK), 2)
    return img


class FitRimEllipseTest(unittest.TestCase):
    def test_circle_ratio_is_near_one(self):
        ellipse = fit_rim_ellipse(_dial_image())
        self.assertIsNotNone(ellipse)
        self.assertAlmostEqual(ellipse['ratio'], 1.0, delta=0.05)
        self.assertGreaterEqual(ellipse['axes'][0], ellipse['axes'][1])
        self.assertLess(ellipse['residual'], 0.03)

    def test_horizontally_shrunk_circle_has_vertical_major_axis(self):
        ellipse = fit_rim_ellipse(_shrunk_dial(1.15))
        self.assertIsNotNone(ellipse)
        self.assertAlmostEqual(ellipse['ratio'], 1.15, delta=0.03)
        self.assertAlmostEqual(ellipse['angle_deg'], 90.0, delta=3.0)

    def test_rotated_ellipse_reports_major_axis_angle(self):
        ellipse = fit_rim_ellipse(_ellipse_image(170, 140, 30.0))
        self.assertIsNotNone(ellipse)
        self.assertAlmostEqual(ellipse['ratio'], 170.0 / 140.0, delta=0.03)
        delta = abs(ellipse['angle_deg'] - 30.0)
        self.assertLess(min(delta, 180.0 - delta), 3.0)

    def test_blank_image_returns_none(self):
        self.assertIsNone(
            fit_rim_ellipse(np.full((320, 320, 3), WHITE, dtype=np.uint8))
        )

    def test_degenerate_inputs_return_none(self):
        self.assertIsNone(fit_rim_ellipse(None))
        self.assertIsNone(fit_rim_ellipse(np.zeros((0, 0, 3), dtype=np.uint8)))
        self.assertIsNone(fit_rim_ellipse(np.zeros((1, 1, 3), dtype=np.uint8)))


class RectifyTest(unittest.TestCase):
    def test_circle_is_not_rectified(self):
        img = _dial_image()
        out, info = rectify(img)
        self.assertFalse(info['applied'])
        self.assertEqual(info['reason'], 'below_threshold')
        self.assertIs(out, img)
        self.assertIsNone(info['H'])
        self.assertIsNone(info['out_size'])
        self.assertIsNotNone(info['ratio'])
        self.assertLess(info['ratio'], 1.08)

    def test_horizontal_ellipse_is_rectified(self):
        img = _ellipse_image(170, 140, 0.0)
        out, info = rectify(img)
        self.assertTrue(info['applied'])
        self.assertEqual(info['reason'], 'applied')
        self.assertIsNot(out, img)
        self.assertAlmostEqual(info['ratio'], 170.0 / 140.0, delta=0.03)
        self.assertEqual(len(info['H']), 3)
        self.assertEqual(len(info['H'][0]), 3)
        self.assertEqual(len(info['out_size']), 2)
        corrected = fit_rim_ellipse(out)
        self.assertIsNotNone(corrected)
        self.assertLess(corrected['ratio'], 1.03)

    def test_horizontally_shrunk_circle_is_rectified(self):
        img = _shrunk_dial(1.15)
        out, info = rectify(img)
        self.assertTrue(info['applied'])
        self.assertAlmostEqual(info['ratio'], 1.15, delta=0.03)
        self.assertIsNot(out, img)
        corrected = fit_rim_ellipse(out)
        self.assertIsNotNone(corrected)
        self.assertLess(corrected['ratio'], 1.03)

    def test_vertical_ellipse_is_rectified(self):
        img = _ellipse_image(150, 120, 90.0)
        out, info = rectify(img)
        self.assertTrue(info['applied'])
        corrected = fit_rim_ellipse(out)
        self.assertIsNotNone(corrected)
        self.assertLess(corrected['ratio'], 1.03)

    def test_rotated_ellipse_30deg_becomes_circle(self):
        img = _ellipse_image(170, 140, 30.0)
        out, info = rectify(img)
        self.assertTrue(info['applied'])
        self.assertAlmostEqual(info['ratio'], 170.0 / 140.0, delta=0.03)
        corrected = fit_rim_ellipse(out)
        self.assertIsNotNone(corrected)
        self.assertLess(corrected['ratio'], 1.03)

    def test_too_oblique_is_not_rectified(self):
        img = _ellipse_image(200, 100, 0.0)
        out, info = rectify(img)
        self.assertFalse(info['applied'])
        self.assertEqual(info['reason'], 'too_oblique')
        self.assertIs(out, img)
        self.assertAlmostEqual(info['ratio'], 2.0, delta=0.05)

    def test_center_circle_preferred_over_larger_offset_shadow(self):
        img = _center_circle_with_offset_shadow()
        ellipse = fit_rim_ellipse(img)
        self.assertIsNotNone(ellipse)
        self.assertLess(ellipse['ratio'], 1.08)
        cx, cy = ellipse['center']
        self.assertLess(abs(cx - 350.0), 15.0)
        self.assertLess(abs(cy - 350.0), 15.0)
        out, info = rectify(img)
        self.assertFalse(info['applied'])
        self.assertEqual(info['reason'], 'below_threshold')
        self.assertIs(out, img)

    def test_blank_image_is_no_rim(self):
        img = np.full((300, 300, 3), WHITE, dtype=np.uint8)
        out, info = rectify(img)
        self.assertFalse(info['applied'])
        self.assertEqual(info['reason'], 'no_rim')
        self.assertIs(out, img)
        self.assertIsNone(info['ratio'])

    def test_degenerate_inputs_are_no_rim(self):
        for img in (None, np.zeros((0, 0, 3), dtype=np.uint8),
                    np.zeros((1, 1, 3), dtype=np.uint8)):
            out, info = rectify(img)
            self.assertFalse(info['applied'])
            self.assertEqual(info['reason'], 'no_rim')
            self.assertIs(out, img)


if __name__ == '__main__':
    unittest.main()
