"""Houghで得た針候補から、指示針を色で選ぶ補助関数。"""
import math

import cv2
import numpy as np


def _line_length(line):
    """線分の長さを返す。"""
    x1, y1, x2, y2 = line
    return math.hypot(x2 - x1, y2 - y1)


def _red_fraction_in_mask(hsv, mask, *, min_saturation=100):
    """指定マスク内での赤画素の割合を返す。"""
    sampled = mask > 0
    count = int(np.count_nonzero(sampled))
    if count == 0:
        return 0.0

    hue = hsv[:, :, 0]
    saturation = hsv[:, :, 1]
    value = hsv[:, :, 2]
    # OpenCVのHは0〜179（1単位=2度）。赤は0度をまたぐため0〜10/170〜179
    # （±20度）とし、S>=min_saturationで白・黒・灰色を除外する。V>=50は
    # 暗部の色相ノイズを除きつつ、暗い赤塗装は残すための下限である。
    red = (((hue <= 10) | (hue >= 170)) &
           (saturation >= min_saturation) & (value >= 50))
    return float(np.count_nonzero(red & sampled)) / count


def _is_red_candidate(hsv, line, *, min_saturation=100, min_fraction=0.08):
    """線分周辺で赤色が十分な割合を占めるかを返す。"""
    h, w = hsv.shape[:2]
    x1, y1, x2, y2 = line

    line_mask = np.zeros((h, w), dtype=np.uint8)
    # Hough線が針の輪郭上に出ることもあるため、中心線の両側2pxも調べる。
    cv2.line(line_mask, (x1, y1), (x2, y2), 255, 5)
    # 5px幅の標本帯では細い針でも赤画素が帯全体の約1割になる。8%未満なら
    # 赤い文字や圧縮ノイズの偶然の混入として扱う。
    return _red_fraction_in_mask(hsv, line_mask, min_saturation=min_saturation) >= min_fraction


def _is_low_sat_red_above_bg(hsv, line, *, min_saturation=75, min_fraction=0.25, min_bg_margin=0.15):
    """線分自体が両脇の背景より十分に低彩度赤かを判定する。"""
    h, w = hsv.shape[:2]
    x1, y1, x2, y2 = line

    line_mask = np.zeros((h, w), dtype=np.uint8)
    cv2.line(line_mask, (x1, y1), (x2, y2), 255, 5)
    line_frac = _red_fraction_in_mask(hsv, line_mask, min_saturation=min_saturation)
    if line_frac < min_fraction:
        return False

    wide_mask = np.zeros((h, w), dtype=np.uint8)
    inner_mask = np.zeros((h, w), dtype=np.uint8)
    cv2.line(wide_mask, (x1, y1), (x2, y2), 255, 15)
    cv2.line(inner_mask, (x1, y1), (x2, y2), 255, 7)
    bg_mask = np.where((wide_mask > 0) & (inner_mask == 0), np.uint8(255), np.uint8(0))
    bg_frac = _red_fraction_in_mask(hsv, bg_mask, min_saturation=min_saturation)
    return (line_frac - bg_frac) >= min_bg_margin


def _outward(line, center):
    p, q = np.asarray(line, dtype=float).reshape(2, 2)
    origin = np.asarray(center, dtype=float)
    far = p if np.linalg.norm(p - origin) > np.linalg.norm(q - origin) else q
    axis = (q - p) / _line_length(line)
    return (-axis if np.dot(far - origin, axis) < 0 else axis), far


def _support_length(edges, center, axis, far, start, stop, gap):
    normal = np.array([-axis[1], axis[0]])
    offset = np.dot(far - center, normal)
    radii = np.arange(start, stop)
    points = center + radii[:, None] * axis + offset * normal
    strip = points[:, None, :] + np.arange(-2, 3)[None, :, None] * normal
    x, y = np.rint(strip).astype(int).transpose(2, 0, 1)
    h, w = edges.shape
    valid = (0 <= x) & (x < w) & (0 <= y) & (y < h)
    supported = np.any(
        valid & (edges[y.clip(0, h - 1), x.clip(0, w - 1)] > 0), axis=1
    )

    last = -1
    for index in np.flatnonzero(supported):
        if index - last - 1 > gap:
            break
        last = index
    return int(last + 1)


def _valid_support_bounds(support_bounds):
    if not isinstance(support_bounds, (tuple, list)) or len(support_bounds) != 2:
        return None
    start, stop = int(support_bounds[0]), int(support_bounds[1])
    if start < 0 or stop <= start:
        return None
    return start, stop


def _select_by_support(hsv, candidates, longest, center, edges, bounds):
    if _line_length(longest) == 0:
        return None
    origin = np.asarray(center, dtype=float)
    start, stop = bounds
    axis, far = _outward(longest, origin)
    is_red = _is_red_candidate(hsv, longest)
    span = stop - start
    gap = max(2, round(span * 0.02))
    margin = max(3, math.ceil(span * 0.05))
    longest_support = _support_length(edges, origin, axis, far, start, stop, gap)

    best_rival = None
    best_rival_key = None
    cos_same_dir = math.cos(math.radians(10))

    for line in candidates:
        line_len = _line_length(line)
        if line_len == 0:
            continue
        other_axis, other_far = _outward(line, origin)
        if abs(np.dot(axis, other_axis)) >= cos_same_dir:
            continue
        if _is_red_candidate(hsv, line) == is_red:
            continue
        length = _support_length(edges, origin, other_axis, other_far, start, stop, gap)
        # 同点時は線分長・座標で決定的に選び、候補の並び順に依存させない。
        key = (length, line_len, line)
        if best_rival_key is None or key > best_rival_key:
            best_rival = line
            best_rival_key = key

    if best_rival is None:
        return None
    if best_rival_key[0] >= longest_support + margin:
        return best_rival
    return longest


def select_indicator_candidate(img, candidates, *, center=None, edges=None, support_bounds=None):
    """
    針候補から指示針を選ぶ。

    候補が1本なら色を見ずに返す。support_bounds が指定され赤・非赤が別方向で
    競合するときは中心から外向きの連続支持区間で比較し、未指定時は従来どおり
    赤くない候補を優先する。
    """
    normalized = [tuple(int(v) for v in line) for line in candidates]
    if not normalized:
        return None
    if len(normalized) == 1:
        return normalized[0]

    longest = max(normalized, key=_line_length)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)

    bounds = _valid_support_bounds(support_bounds) if (center is not None and edges is not None) else None
    if bounds is not None:
        supported_choice = _select_by_support(hsv, normalized, longest, center, edges, bounds)
        if supported_choice is not None:
            return supported_choice

    # 低彩度の赤い置き針（S>=100では赤判定をすり抜けるが S>=75 で25%以上赤、
    # かつ両脇の背景帯より赤割合が十分高い）が最長候補になった場合、
    # 中心付近から別方向に伸びる高彩度赤針または非赤針を優先する。
    longest_length = _line_length(longest)
    if (bounds is None and center is not None and longest_length > 0
            and not _is_red_candidate(hsv, longest)
            and _is_low_sat_red_above_bg(hsv, longest)):
        origin = np.asarray(center, dtype=float)
        longest_axis, _ = _outward(longest, origin)
        same_direction = math.cos(math.radians(10))

        for line in sorted(normalized, key=lambda l: (_line_length(l), l), reverse=True):
            if _line_length(line) < 0.65 * longest_length:
                break
            endpoints = np.asarray(line, dtype=float).reshape(2, 2)
            if np.linalg.norm(endpoints - origin, axis=1).min() > 0.30 * longest_length:
                continue
            axis, _ = _outward(line, origin)
            if np.dot(axis, longest_axis) >= same_direction:
                continue
            if (_is_red_candidate(hsv, line)
                    or not _is_red_candidate(hsv, line, min_saturation=75)):
                return line

    if not _is_red_candidate(hsv, longest):
        return longest

    # 針は同じ中心から目盛り帯まで伸びるため、別の針なら最長候補とほぼ
    # 同じ長さになる。ここでは95%以上を「同程度」とし、短い文字・目盛りの
    # 線分を第2の針と誤認して既存の赤針計器を変えないようにする。
    comparable_length = _line_length(longest) * 0.95
    non_red = [line for line in normalized
               if _line_length(line) >= comparable_length and
               not _is_red_candidate(hsv, line)]
    return max(non_red, key=_line_length) if non_red else longest
