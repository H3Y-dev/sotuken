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
        """赤針と同方向（10度以内）の非赤候補だけに支持があっても、競合から除外して最長の赤を維持する。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)
        same_dir_non_red = (120, 120, 200, 126)  # 約4.3度
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, same_dir_non_red[:2], same_dir_non_red[2:], (255, 255, 255), 3)

        # 赤針(y=120)にはエッジを置かず、同方向の非赤線(y=124..126)だけに長い支持を置く。
        edges = np.zeros((240, 240), dtype=np.uint8)
        edges[125, 130:205] = 255

        chosen = select_indicator_candidate(
            img, [red_line, same_dir_non_red],
            center=center, edges=edges, support_bounds=(10, 90),
        )
        self.assertEqual(chosen, red_line)

    def test_support_keeps_longest_below_margin_and_switches_at_exact_margin(self):
        """差が閾値未満なら最長を維持し、stop境界以遠のエッジは無視、ちょうど閾値で切り替わる。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)
        non_red_line = (120, 120, 120, 20)
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, non_red_line[:2], non_red_line[2:], (255, 255, 255), 5)

        # bounds=(10, 60): span=50, margin=3。両者とも r=10..59 を連続支持し、非赤は stop=60 以遠にも連続延長。
        edges = np.zeros((240, 240), dtype=np.uint8)
        edges[120, 130:180] = 255
        edges[20:111, 120] = 255  # r=10..100 まで途切れず連続（stop=60以遠を無視しないと勝つ）
        chosen_equal = select_indicator_candidate(
            img, [red_line, non_red_line],
            center=center, edges=edges, support_bounds=(10, 60),
        )
        self.assertEqual(chosen_equal, red_line)

        # 赤を r=10..56 (支持47)、非赤を r=10..59 (支持50、差=3==margin) にすると切り替わる。
        edges[120, 177:180] = 0
        chosen_exact = select_indicator_candidate(
            img, [red_line, non_red_line],
            center=center, edges=edges, support_bounds=(10, 60),
        )
        self.assertEqual(chosen_exact, non_red_line)

    def test_support_tie_breaker_is_independent_of_candidate_order(self):
        """対抗候補が支持長で同点のとき、並び順にかかわらず長い候補を決定的に選ぶ。"""
        img = np.zeros((240, 240, 3), dtype=np.uint8)
        center = (120, 120)
        red_line = (120, 120, 220, 120)         # 最長(100)だが支持なし
        short_non_red = (120, 120, 120, 60)     # 上向き・長さ60
        long_non_red = (120, 120, 120, 200)     # 下向き・長さ80（赤線と直交）
        cv2.line(img, red_line[:2], red_line[2:], (0, 0, 255), 5)
        cv2.line(img, short_non_red[:2], short_non_red[2:], (255, 255, 255), 5)
        cv2.line(img, long_non_red[:2], long_non_red[2:], (255, 255, 255), 5)

        edges = np.zeros((240, 240), dtype=np.uint8)
        # 両非赤候補とも r=10..59 で同点支持(50)
        edges[61:111, 120] = 255
        edges[130:180, 120] = 255

        c1 = select_indicator_candidate(
            img, [red_line, short_non_red, long_non_red],
            center=center, edges=edges, support_bounds=(10, 60),
        )
        c2 = select_indicator_candidate(
            img, [red_line, long_non_red, short_non_red],
            center=center, edges=edges, support_bounds=(10, 60),
        )
        self.assertEqual(c1, long_non_red)
        self.assertEqual(c2, long_non_red)

    def test_low_sat_red_max_hand_switches_to_shorter_high_sat_red_indicator(self):
        """低彩度の赤い置き針（最長）より、別方向の高彩度の赤い指示針（約84%長）を選ぶ。"""
        img = np.zeros((260, 260, 3), dtype=np.uint8)
        center = (130, 130)
        low_sat_red = (130, 130, 240, 130)     # 長さ110、HSV S≈85 (BGR: 120, 120, 180)
        high_sat_red = (130, 130, 38, 130)     # 長さ92 (83.6%)、HSV S=255 (BGR: 0, 0, 220)
        cv2.line(img, low_sat_red[:2], low_sat_red[2:], (120, 120, 180), 5)
        cv2.line(img, high_sat_red[:2], high_sat_red[2:], (0, 0, 220), 5)

        chosen = select_indicator_candidate(img, [low_sat_red, high_sat_red], center=center)
        self.assertEqual(chosen, high_sat_red)

    def test_low_sat_red_max_hand_switches_to_shorter_black_indicator(self):
        """低彩度の赤い置き針（最長）より、別方向の黒い指示針（約84%長）を選ぶ。"""
        img = np.full((260, 260, 3), 240, dtype=np.uint8)
        center = (130, 130)
        low_sat_red = (130, 130, 240, 130)     # 長さ110、S≈85
        black_indicator = (130, 130, 38, 130)  # 長さ92 (83.6%)、黒
        cv2.line(img, low_sat_red[:2], low_sat_red[2:], (120, 120, 180), 5)
        cv2.line(img, black_indicator[:2], black_indicator[2:], (20, 20, 20), 5)

        chosen = select_indicator_candidate(img, [low_sat_red, black_indicator], center=center)
        self.assertEqual(chosen, black_indicator)

    def test_low_sat_red_kept_when_only_same_dir_or_far_from_center(self):
        """低彩度赤針のみで同方向輪郭や中心から離れた線しかない場合は赤針を保持する。"""
        img = np.full((260, 260, 3), 240, dtype=np.uint8)
        center = (130, 130)
        low_sat_red = (130, 130, 240, 130)      # 長さ110
        same_dir_edge = (130, 130, 225, 136)    # 約3.6度（同方向）
        far_line = (10, 20, 100, 20)            # 中心から離れている
        cv2.line(img, low_sat_red[:2], low_sat_red[2:], (120, 120, 180), 5)
        cv2.line(img, same_dir_edge[:2], same_dir_edge[2:], (20, 20, 20), 3)
        cv2.line(img, far_line[:2], far_line[2:], (20, 20, 20), 5)

        chosen = select_indicator_candidate(
            img, [low_sat_red, same_dir_edge, far_line], center=center
        )
        self.assertEqual(chosen, low_sat_red)

    def test_black_needle_on_reddish_background_is_not_replaced(self):
        """赤みのある背景上の最長黒針は、背景色の混入で短い影線へ置き換わらない。"""
        # 背景を低彩度の赤み（BGR=(120,120,180), S≈85）で塗る
        img = np.full((260, 260, 3), (120, 120, 180), dtype=np.uint8)
        center = (130, 130)
        black_needle = (130, 130, 240, 130)  # 長さ110、細い黒針（周囲に背景色が混ざる）
        shadow_line = (130, 130, 130, 45)    # 長さ85（77%）、別方向の影線
        cv2.line(img, black_needle[:2], black_needle[2:], (20, 20, 20), 2)
        cv2.line(img, shadow_line[:2], shadow_line[2:], (30, 30, 30), 2)

        chosen = select_indicator_candidate(img, [black_needle, shadow_line], center=center)
        self.assertEqual(chosen, black_needle)


if __name__ == '__main__':
    unittest.main()
