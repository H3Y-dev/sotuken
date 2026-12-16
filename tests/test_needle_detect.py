"""指示針と赤い管理指針を色で区別する小さな単体テスト。"""
import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from needle_detect import select_indicator_candidate


class TestSelectIndicatorCandidate(unittest.TestCase):

    def test_prefers_non_red_candidate_when_white_and_red_needles_exist(self):
        """複数候補なら、赤い管理指針より白い指示針を選ぶ。"""
        img = np.zeros((160, 160, 3), dtype=np.uint8)
        white_line = (80, 80, 10, 80)
        red_line = (80, 80, 130, 30)
        cv2.line(img, white_line[:2], white_line[2:], (255, 255, 255), 5)
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)

        chosen = select_indicator_candidate(img, [red_line, white_line])

        self.assertEqual(chosen, white_line)

    def test_keeps_a_single_red_candidate(self):
        """赤針だけの計器では、色を理由に針を捨てない。"""
        img = np.zeros((160, 160, 3), dtype=np.uint8)
        red_line = (80, 80, 130, 30)
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)

        chosen = select_indicator_candidate(img, [red_line])

        self.assertEqual(chosen, red_line)

    def test_support_prefers_continuous_non_red_over_broken_longest_red(self):
        """最長の赤い置き針がハブ直後で途切れ、短い非赤候補が連続支持されるなら非赤を選ぶ。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)       # 長さ100（最長）
        non_red_line = (120, 120, 120, 40)    # 長さ80（95%未満）
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, non_red_line[:2], non_red_line[2:], (255, 255, 255), 5)

        edges = np.zeros((240, 240), dtype=np.uint8)
        # 赤はハブ直後 r=10..20 のみ支持、遠方 r=70..95 にノイズエッジ
        edges[120, 130:141] = 255
        edges[118:123, 190:215] = 255
        # 非赤は横ずれ1pxの片縁が r=10..80 まで連続支持
        edges[40:111, 121] = 255

        chosen = select_indicator_candidate(
            img, [red_line, non_red_line],
            center=center, edges=edges, support_bounds=(10, 90),
        )
        self.assertEqual(chosen, non_red_line)

    def test_support_prefers_continuous_red_main_needle_over_broken_non_red(self):
        """赤い主針が短い欠落を挟んで続き、非赤の最長候補が途中で途切れるなら赤を選ぶ。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        non_red_line = (120, 120, 220, 120)   # 最長
        red_line = (120, 120, 120, 40)
        cv2.line(img, non_red_line[:2], non_red_line[2:], (255, 255, 255), 5)
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)

        edges = np.zeros((240, 240), dtype=np.uint8)
        # 非赤は両縁あるが r=10..30 で途切れる
        edges[119, 130:151] = 255
        edges[121, 130:151] = 255
        # 赤は片縁が r=10..80 で1px欠落(r=45)を挟んで連続支持
        edges[40:111, 121] = 255
        edges[75, 121] = 0

        chosen = select_indicator_candidate(
            img, [non_red_line, red_line],
            center=center, edges=edges, support_bounds=(10, 90),
        )
        self.assertEqual(chosen, red_line)

    def test_support_ignores_same_direction_non_red_edge_of_red_needle(self):
        """赤針と同方向（10度以内）の非赤候補は競合とみなさず最長の赤を維持する。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)
        same_dir_non_red = (120, 120, 200, 126)  # 約4.3度
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, same_dir_non_red[:2], same_dir_non_red[2:], (255, 255, 255), 3)

        edges = np.zeros((240, 240), dtype=np.uint8)
        edges[120:127, 130:210] = 255

        chosen = select_indicator_candidate(
            img, [red_line, same_dir_non_red],
            center=center, edges=edges, support_bounds=(10, 90),
        )
        self.assertEqual(chosen, red_line)

    def test_support_keeps_longest_when_diff_below_margin_and_ignores_beyond_stop(self):
        """支持長の差が閾値未満なら最長Hough候補を維持し、目盛り帯以遠のエッジは無視する。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)
        non_red_line = (120, 120, 120, 30)
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, non_red_line[:2], non_red_line[2:], (255, 255, 255), 5)

        edges = np.zeros((240, 240), dtype=np.uint8)
        # 両者とも r=10..60（長さ50）で支持。非赤は r=61..62(+2 < margin=4) と stop=90 以遠にエッジあり
        edges[120, 130:180] = 255
        edges[58:111, 120] = 255
        edges[10:30, 120] = 255

        chosen = select_indicator_candidate(
            img, [red_line, non_red_line],
            center=center, edges=edges, support_bounds=(10, 90),
        )
        self.assertEqual(chosen, red_line)


if __name__ == '__main__':
    unittest.main()
