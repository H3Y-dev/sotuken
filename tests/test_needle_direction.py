"""針の向き（180度反転）と、針でない線の棄却の単体テスト。

2026-12-16: 記録ID22〜24の誤読（実針20.0℃に対して114.24／81.57／0.0）を受けて、
「中心から暗い画素が長く続く側を針の向きとする」「目盛り半径に届かない線は
針として採用しない」ことを固定する。
"""
import os
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import meter_reader


class NeedleRunTest(unittest.TestCase):
    def test_run_is_longer_on_the_painted_side(self):
        """中心から見て、暗い画素がある側だけ長く測れる。"""
        mask = np.zeros((200, 200), dtype=bool)
        mask[98:103, 60:160] = True
        inside = meter_reader._needle_run(mask, 50, 100, 1.0, 0.0)
        outside = meter_reader._needle_run(mask, 50, 100, -1.0, 0.0)
        self.assertGreater(inside, 70)
        self.assertEqual(outside, 0)

    def test_run_stops_at_max_scan(self):
        """走査の上限を超えて測らない（盤面の外の線を拾わない）。"""
        mask = np.zeros((200, 200), dtype=bool)
        mask[:, 50:] = True
        run = meter_reader._needle_run(mask, 50, 100, 1.0, 0.0, max_scan=80)
        self.assertLessEqual(run, 50)


class NeedleDirectionTest(unittest.TestCase):
    def test_direction_follows_paint_not_far_endpoint(self):
        """Hough線が針の尾側まで伸びても、塗りがある側を向きにする。"""
        img = np.full((200, 200, 3), 200, dtype=np.uint8)
        cv2.line(img, (100, 100), (170, 100), (30, 30, 30), 5)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
        mask = meter_reader._needle_mask(img)

        entry = meter_reader._evaluate_needle_line(
            img, mask, edges, (100, 100), (10, 100, 170, 100),
            gap_thresh=8, max_scan=200, run_limit=200)

        self.assertIsNotNone(entry)
        self.assertAlmostEqual(entry['direction'][0], 1.0)
        self.assertAlmostEqual(entry['direction'][1], 0.0)
        self.assertGreater(entry['paint_run'], 30)

    def test_light_needle_keeps_previous_direction(self):
        """色の付かない針（白い針など）では、従来どおり遠い端点を向きにする。"""
        img = np.full((200, 200, 3), 200, dtype=np.uint8)
        cv2.line(img, (100, 100), (170, 100), (255, 255, 255), 5)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
        mask = meter_reader._needle_mask(img)

        entry = meter_reader._evaluate_needle_line(
            img, mask, edges, (100, 100), (10, 100, 170, 100),
            gap_thresh=8, max_scan=200, run_limit=200)

        self.assertIsNotNone(entry)
        self.assertFalse(entry['has_paint'])
        self.assertAlmostEqual(entry['direction'][0], -1.0)


class RejectNonNeedleLineTest(unittest.TestCase):
    def _meter(self):
        img = np.full((300, 300, 3), 200, dtype=np.uint8)
        cv2.line(img, (100, 100), (205, 100), (30, 30, 30), 5)   # 針（右向き）
        cv2.line(img, (100, 100), (100, 140), (30, 30, 30), 5)   # 針でない短い線（下）
        return img

    def test_rejects_line_that_does_not_reach_the_scale_radius(self):
        """目盛り半径に届かない線（画面の筋など）を針にせず、届く線を選ぶ。"""
        stub = (100, 100, 100, 140)
        with patch('meter_reader.select_indicator_candidate', return_value=stub):
            needle = meter_reader.detect_needle(
                self._meter(), (100, 100), scale_radius=100, min_continuity=0.0)

        self.assertIsNotNone(needle)
        self.assertAlmostEqual(needle['direction'][0], 1.0)
        self.assertAlmostEqual(needle['direction'][1], 0.0)
        self.assertGreater(needle['tip'][0], 190)

    def test_returns_none_when_no_candidate_reaches_the_scale_radius(self):
        """どの候補も届かなければ、誤った値ではなく検出失敗にする。"""
        line = (100, 98, 205, 98)
        with patch('meter_reader.select_indicator_candidate', return_value=line):
            needle = meter_reader.detect_needle(
                self._meter(), (100, 100), scale_radius=1000, min_continuity=0.0)

        self.assertIsNone(needle)


if __name__ == "__main__":
    unittest.main()
