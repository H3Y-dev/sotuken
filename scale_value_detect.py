"""
RapidOCR（PaddleOCRのPP-OCR系モデルをONNX Runtimeで実行するライブラリ）で
盤面上の数字を読み取り、既に検出済みの目盛り線（tick_detect.detect_scale_ticks）
と角度で対応付けることで、0目盛り・フルスケール目盛りの位置と値を自動決定する。

OCR＋目盛り対応付けだけでは対応付けできた数字が少なく信頼度が低い場合、
VLM（vlm_scale_value）に「min_value/max_valueが何か」だけを問い合わせ、
その値に一致するOCR数字の位置を探す形でフォールバックする。
VLMは値の意味理解は得意だが精密な位置推定は苦手なため、
位置はあくまでOCR＋目盛り検出側で特定する役割分担にしている。
"""

import math
import re
import threading
from statistics import median

import cv2
import numpy as np

import tick_detect
import vlm_scale_value
from primary_scale import split_number_bands, needs_primary_recheck

_engine = None
_load_lock = threading.Lock()


def _load_engine():
    global _engine
    if _engine is not None:
        return _engine
    with _load_lock:
        if _engine is None:  # ロック待ちの間に他スレッドが読み込み済みの場合
            from rapidocr import RapidOCR
            _engine = RapidOCR()
    return _engine


_NUMBER_RE = re.compile(r'-?\d+(\.\d+)?')

# OCRが数字と紛らわしい文字を誤認識するケースの補正用
# （例: "0"を"O"、"1"を"l"/"I"と読むなど）。
# 変換後に全体が数字パターンに一致する場合のみ採用するため、
# 数字と無関係な文字列（"PRESSURE"等）を誤って数値化する心配はない。
_CONFUSION_MAP = str.maketrans({
    'O': '0', 'o': '0', 'Q': '0', 'D': '0',
    'l': '1', 'I': '1', '|': '1',
    'Z': '2',
    'S': '5', 's': '5',
    'G': '6', 'b': '6',
    'B': '8',
    'g': '9', 'q': '9',
})


def _normalize_ocr_text(text):
    return text.translate(_CONFUSION_MAP)


def _split_merged_number_boxes(candidates):
    """隣接ラベルを一つに読んだ、幅が不自然に広い整数ボックスを分割する。"""
    character_widths = []
    for candidate in candidates:
        text = candidate['text']
        if text.isdigit():
            width = candidate['x_right'] - candidate['x_left']
            character_widths.append(width / len(text))
    if not character_widths:
        return candidates

    sorted_widths = sorted(character_widths)
    middle = len(sorted_widths) // 2
    if len(sorted_widths) % 2:
        typical_width = sorted_widths[middle]
    else:
        typical_width = (sorted_widths[middle - 1] + sorted_widths[middle]) / 2.0

    split_candidates = []
    for candidate in candidates:
        text = candidate['text']
        width = candidate['x_right'] - candidate['x_left']
        # 134730では融合ボックスが正常値の1.24倍に留まるため、実測に合わせて
        # 1.2倍とする。後続の等差列・先頭ゼロの検証で誤分割を抑止する。
        if (not text.isdigit() or len(text) % 2 or
                width / len(text) < typical_width * 1.2):
            split_candidates.append(candidate)
            continue

        half = len(text) // 2
        left_text = text[:half]
        right_text = text[half:]
        # ``2000 -> 20, 00`` のように、正当な4桁ラベルを壊さない。
        if ((len(left_text) > 1 and left_text.startswith('0')) or
                (len(right_text) > 1 and right_text.startswith('0'))):
            split_candidates.append(candidate)
            continue

        left_value = float(left_text)
        right_value = float(right_text)
        step = abs(right_value - left_value)
        other_values = [item['value'] for item in candidates if item is not candidate]
        if step == 0 or not other_values:
            split_candidates.append(candidate)
            continue

        # 分割した二値と既存値が同じ刻みの並びになることを確認する。
        # 近傍に1刻み差の既存値があり、全既存値も同じ格子上にある場合だけ採用する。
        has_neighbor = any(
            abs(value - left_value) == step or abs(value - right_value) == step
            for value in other_values
        )
        on_same_grid = all(
            abs((value - left_value) / step - round((value - left_value) / step)) < 1e-6
            for value in other_values
        )
        if not has_neighbor or not on_same_grid:
            split_candidates.append(candidate)
            continue

        midpoint = (candidate['x_left'] + candidate['x_right']) / 2.0
        left_candidate = candidate.copy()
        left_candidate.update({
            'text': left_text,
            'value': left_value,
            'x': (candidate['x_left'] + midpoint) / 2.0,
        })
        right_candidate = candidate.copy()
        right_candidate.update({
            'text': right_text,
            'value': right_value,
            'x': (midpoint + candidate['x_right']) / 2.0,
        })
        split_candidates.extend([left_candidate, right_candidate])

    return split_candidates


def _mask_qr_for_ocr(img):
    """読み取れたQRを囲む白い四角板だけを、周囲の色で埋める。"""
    if not isinstance(img, np.ndarray) or img.ndim not in (2, 3) or not img.size:
        return img
    from manager.qr_decode import _get_wechat_detector

    detector = _get_wechat_detector()
    if detector is None or min(img.shape[:2]) < 64:
        return img
    try:
        texts, boxes = detector.detectAndDecode(img)
    except cv2.error:
        return img
    if not texts:
        return img
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    # shortcut: 背景から分離した白板だけ対象, 同色背景の救済が必要なら局所OCRへ切り替える。
    _, white = cv2.threshold(gray, 245, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    masked = img
    for text, box in zip(texts, boxes):
        if not text:
            continue
        qr_area = abs(cv2.contourArea(box))
        for contour in contours:
            area = cv2.contourArea(contour)
            if not 1.5 * qr_area < area < 5 * qr_area:
                continue
            polygon = cv2.approxPolyDP(contour, cv2.arcLength(contour, True) * .02, True)
            if len(polygon) != 4 or not cv2.isContourConvex(polygon):
                continue
            if not all(cv2.pointPolygonTest(polygon, tuple(map(float, point)), False) > 0
                       for point in box):
                continue
            mask = np.zeros(gray.shape, np.uint8)
            cv2.fillConvexPoly(mask, polygon, 255)
            ring = cv2.dilate(mask, np.ones((11, 11), np.uint8)) - mask
            if not np.any(ring):
                continue
            if masked is img:
                masked = img.copy()
            masked[mask != 0] = np.median(img[ring != 0], axis=0)
            break
    return masked


def read_scale_numbers(img):
    """
    盤面上の数字をOCRで検出する。
    戻り値: [{'value': float, 'x': float, 'y': float, 'score': float}, ...]
    """
    engine = _load_engine()
    result = engine(img)
    candidates = []
    if result is None or result.boxes is None:
        return candidates

    for box, text, score in zip(result.boxes, result.txts, result.scores):
        text = text.strip()
        normalized = _normalize_ocr_text(text)
        if not _NUMBER_RE.fullmatch(normalized):
            continue
        try:
            value = float(normalized)
        except ValueError:
            continue
        # シリアル番号・型番等、桁数の多い数字は目盛りの値ではないので除外
        if abs(value) >= 10000:
            continue

        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        candidates.append({
            'text': normalized,
            'value': value,
            'x_left': float(min(xs)),
            'x_right': float(max(xs)),
            'x': float(sum(xs) / len(xs)),
            'y': float(sum(ys) / len(ys)),
            'score': float(score),
        })

    numbers = []
    for candidate in _split_merged_number_boxes(candidates):
        numbers.append({
            'value': candidate['value'],
            'x': candidate.get(
                'x', (candidate['x_left'] + candidate['x_right']) / 2.0),
            'y': candidate['y'],
            'score': candidate['score'],
        })
    return numbers


def _read_scale_numbers_tiled(img):
    """全体OCRで落ちた小さい数字を、重なる4区画の拡大OCRで読み直す。"""
    h, w = img.shape[:2]
    numbers = []
    for y0, y1 in ((0, (h * 3 + 4) // 5), (h * 2 // 5, h)):
        for x0, x1 in ((0, (w * 3 + 4) // 5), (w * 2 // 5, w)):
            crop = cv2.resize(img[y0:y1, x0:x1], None, fx=2, fy=2,
                              interpolation=cv2.INTER_CUBIC)
            for number in read_scale_numbers(crop):
                number = dict(number, x=x0 + number['x'] / 2,
                              y=y0 + number['y'] / 2)
                duplicate = next((old for old in numbers
                                  if old['value'] == number['value'] and
                                  math.hypot(old['x'] - number['x'],
                                             old['y'] - number['y']) <= min(h, w) * 0.015), None)
                if duplicate is None:
                    numbers.append(number)
                elif number['score'] > duplicate['score']:
                    duplicate.update(number)
    return numbers


# 主目盛りは副目盛りn本ごとに1本現れる。n=1（隣り合う目盛りが両方とも
# 主目盛り）はメータとしてあり得ないし、nが大きすぎるのも実在しない。
_MAJOR_CADENCE_MIN = 2
_MAJOR_CADENCE_MAX = 20
# 数字が直線に乗っているとみなす、通し番号のずれの許容幅（目盛り本数）。
# 印字された数字の重心は目盛り線とぴったり同じ角度には来ない（盤面が斜めに
# 写ると数字の外接矩形が傾き、重心が数度ずれる）。目盛りの間隔が10度未満の
# メータでは、これだけで対応付けが隣の目盛りに1本ずれる。1本のずれは
# 許容し、直線に乗るかどうかで正誤を判断する。
_SLOT_TOLERANCE = 1.2


def _bind_number_tick_indices(numbers, ticks, center, max_angle_deg,
                              major_bonus_deg):
    """各数字に目盛り線を1つだけ割り当て、(数字, 目盛りindex)の一覧を返す。"""
    cx, cy = center
    max_diff = math.radians(max_angle_deg)
    bonus = math.radians(major_bonus_deg)

    # 各数字ごとに最良の目盛り候補を1つだけ選ぶ
    number_candidates = []  # (score, number, tick_idx)
    for n in numbers:
        angle = math.atan2(n['y'] - cy, n['x'] - cx)
        best_score, best_idx = None, None
        for i, t in enumerate(ticks):
            diff = abs(((t['angle'] - angle + math.pi) % (2 * math.pi)) - math.pi)
            if diff >= max_diff:
                continue
            score = diff - bonus if t.get('is_major') else diff
            if best_score is None or score < best_score:
                best_score, best_idx = score, i
        if best_idx is not None:
            number_candidates.append((best_score, n, best_idx))

    number_candidates.sort(key=lambda c: c[0])
    used_ticks = set()
    pairs = []
    for score, n, idx in number_candidates:
        if idx in used_ticks:
            continue
        used_ticks.add(idx)
        pairs.append((n, idx))
    return pairs


def _arc_order(ticks):
    """目盛りを円弧に沿った並び順に直したindex列を返す。

    detect_scale_ticks は角度0を基点に並べて返すので、盤面下部の死角
    （目盛りが無い区間）が配列の途中に来ることがある。そのままだと
    「配列で隣り合う＝1目盛り分だけ離れている」という関係が死角をまたぐ
    ところで崩れ、主目盛りの間隔を数え違える。最大の角度間隔の直後を
    先頭に回し、円弧に沿った順序へ直す。
    """
    n = len(ticks)
    if n < 3:
        return list(range(n))
    angles = [t['angle'] for t in ticks]
    gaps = [(angles[(i + 1) % n] - angles[i]) % (2 * math.pi) for i in range(n)]
    median_gap = sorted(gaps)[n // 2]
    widest = max(range(n), key=lambda i: gaps[i])
    if median_gap <= 0 or gaps[widest] < median_gap * 1.8:
        return list(range(n))
    start = (widest + 1) % n
    return [(start + k) % n for k in range(n)]


def _tick_slots(ticks, order):
    """円弧に沿った目盛りを、等間隔の櫛の何本目かという通し番号に直す。

    目盛り検出は一部を取りこぼすことがある（実測: 気密試験の写真は本来31本
    前後あるはずのところ23本しか出ない）。取りこぼすと「配列で隣同士＝
    1目盛り分」が成り立たなくなり、主目盛りの間隔を数え違える。
    角度の刻み幅で割って通し番号に直せば、欠けていても正しく数えられる。

    戻り値: order と同じ並びの通し番号のリスト。求められなければ None。
    """
    count = len(order)
    if count < 3:
        return None
    angles = [ticks[index]['angle'] for index in order]
    gaps = [(angles[k + 1] - angles[k]) % (2 * math.pi)
            for k in range(count - 1)]
    positive = sorted(gap for gap in gaps if gap > 1e-9)
    if not positive:
        return None
    period = positive[len(positive) // 2]

    def to_slots(unit):
        slots = [0]
        total = 0.0
        for gap in gaps:
            total += gap
            slots.append(int(round(total / unit)))
        return slots

    slots = to_slots(period)
    # 刻み幅の誤差が端まで積み上がるので、全長から刻み幅を求め直して詰める
    if slots[-1] > 0:
        total_angle = sum(gaps)
        slots = to_slots(total_angle / slots[-1])

    # 死角（目盛りの無い区間）が並びの途中に残っていると通し番号が跳ね上がる。
    # そうなっていたら周期の当てはめは信用できないので諦める。
    if slots[-1] > count * 2.5 or slots != sorted(slots):
        return None
    return slots


def _cadence_from_line(marks, slope, intercept):
    """1本の直線に乗る数字を数え、そこから主目盛りの周期と位相を出す。

    戻り値: (乗った数字の数, 残差の合計, 周期, 位相) または不成立なら None
    """
    inliers = [mark for mark in marks
               if abs(mark[0] - (slope * mark[1] + intercept))
               <= _SLOT_TOLERANCE]
    # 過半数が直線から外れるなら、そもそも数字の読みが信用できない
    if len(inliers) < max(3, int(math.ceil(len(marks) * 0.6))):
        return None

    values = sorted(set(mark[1] for mark in inliers))
    steps = [values[k + 1] - values[k] for k in range(len(values) - 1)]
    steps = [step for step in steps if step > 0]
    if not steps:
        return None
    # 印字された数字の最小間隔＝主目盛り1つ分の値
    cadence_float = abs(slope) * min(steps)
    cadence = int(round(cadence_float))
    if abs(cadence_float - cadence) > 0.25:
        return None
    if cadence < _MAJOR_CADENCE_MIN or cadence > _MAJOR_CADENCE_MAX:
        return None

    # 位相は直線そのものから決める。値0のときの通し番号が切片なので、
    # 主目盛りは「切片と同じ余り」を持つ通し番号に並ぶ。
    # 個々の対応付けは1本ずれ得るが、直線は全点から求めているのでずれない。
    phase = int(round(intercept)) % cadence
    residual = sum(abs(mark[0] - (slope * mark[1] + intercept))
                   for mark in inliers)
    return len(inliers), residual, cadence, phase


def _fit_major_cadence(marks):
    """(櫛の通し番号, 値)の組から、主目盛りの周期と位相を頑健に求める。

    値と通し番号は本来1本の直線に乗る（値が1増えると決まった本数だけ進む）。
    ところがOCRは無関係な数字や誤読（100を108と読む等）を混ぜてくるので、
    全点をまとめて平均すると壊れる。そこで2点で決まる直線を総当たりし、
    最も多くの数字が乗る直線を採る。

    周期が整数にならない直線は、その時点で捨てる。誤読を含む直線はここで
    落ちるので、「一番よく乗る直線」を先に選んでから整数性を見てはいけない
    （誤読を含む直線の方が見かけ上よく乗ることがあり、正しい直線が
    選ばれる前に捨てられてしまう）。

    戻り値: (周期, 位相) または当てはまらなければ None
    """
    model = _fit_major_grid_line(marks)
    if model is None:
        return None
    return model['cadence'], model['phase']


def _fit_major_grid_line(marks):
    """主目盛りの周期だけでなく、値と通し番号を結ぶ直線も返す。"""
    count = len(marks)
    best = None
    for i in range(count):
        for j in range(i + 1, count):
            slot_i, value_i = marks[i]
            slot_j, value_j = marks[j]
            if value_j == value_i or slot_j == slot_i:
                continue
            slope = float(slot_j - slot_i) / (value_j - value_i)
            intercept = slot_i - slope * value_i
            model = _cadence_from_line(marks, slope, intercept)
            if model is None:
                continue
            n_inliers, residual, cadence, phase = model
            candidate = (n_inliers, -residual, cadence, phase, slope, intercept)
            if best is None or candidate[:2] > best[:2]:
                best = candidate
    if best is None:
        return None
    return {
        'cadence': best[2],
        'phase': best[3],
        'slope': best[4],
        'intercept': best[5],
    }


def build_tick_grid(numbers, ticks, center, max_angle_deg=12.0):
    """目盛りの等間隔格子と、値との対応（直線）を求める。

    戻り値: dict または求められなければ None
        cadence     … 主目盛りが副目盛り何本ごとに現れるか
        phase       … 主目盛りが乗る通し番号の余り（通し番号 % cadence）
        slope       … 値1あたり通し番号がいくつ進むか
        intercept   … 値0のときの通し番号
        period      … 目盛り1本あたりの角度（ラジアン）
        base_angle  … 通し番号0の目盛りの角度（ラジアン）
        min_slot    … 検出できた目盛りの通し番号の最小
        max_slot    … 同じく最大
        radius      … 目盛りの中心からの距離の中央値
    """
    if not numbers or len(ticks) < 4:
        return None

    order = _arc_order(ticks)
    slots = _tick_slots(ticks, order)
    if slots is None or slots[-1] <= 0:
        return None
    slot_of = dict((tick_index, slots[k])
                   for k, tick_index in enumerate(order))

    # 主目盛りを決める前なので、既存のis_majorの判定には引きずられない。
    pairs = _bind_number_tick_indices(numbers, ticks, center, max_angle_deg, 0.0)
    by_value = {}
    for n, idx in pairs:
        by_value.setdefault(float(n['value']), []).append(slot_of[idx])
    marks = sorted((found[0], value) for value, found in by_value.items()
                   if len(found) == 1)
    if len(marks) < 3:
        return None

    line = _fit_major_grid_line(marks)
    if line is None:
        return None

    angles = [ticks[index]['angle'] for index in order]
    total_angle = sum((angles[k + 1] - angles[k]) % (2 * math.pi)
                      for k in range(len(angles) - 1))
    period = total_angle / slots[-1]
    cx, cy = center
    radii = sorted(math.hypot(t['centroid'][0] - cx, t['centroid'][1] - cy)
                   for t in ticks)
    if period <= 0 or not radii:
        return None

    grid = dict(line)
    grid.update({
        'period': period,
        'base_angle': angles[0],
        'min_slot': min(slots),
        'max_slot': max(slots),
        'radius': radii[len(radii) // 2],
    })
    return grid


def refine_major_ticks_from_numbers(numbers, ticks, center, max_angle_deg=12.0):
    """印字された数字の位置から主目盛りを決め直した目盛り一覧を返す。

    目盛り線の「長さ」で主目盛りを見分ける方法は、実機写真では機能しない。
    盤面が斜めを向いて写るため手前側の副目盛りが奥側の主目盛りより長く写り、
    さらに極座標での長さ計測自体がぶれる（耐圧試験の写真の実測で、同じ種類の
    目盛りの長さが3〜43までばらついた）。長さには主目盛りかどうかの情報が
    ほとんど残っていない。

    一方、数字が印字されているのは必ず主目盛りの位置である。そこで数字が
    付いた目盛りを起点にし、「主目盛りは副目盛りn本ごとに1本」という周期を
    当てはめて、数字が読めなかった位置（針に隠れた0など）も含めて立て直す。
    周期を2以上に限定しているので、主目盛りが隣り合って並ぶことは原理的に無い。

    判定できない場合は入力の ticks をそのまま返す（長さベースの判定に戻す）。
    """
    grid = build_tick_grid(numbers, ticks, center, max_angle_deg=max_angle_deg)
    if grid is None:
        return ticks

    order = _arc_order(ticks)
    slots = _tick_slots(ticks, order)
    if slots is None:
        return ticks

    refined = [dict(tick) for tick in ticks]
    for k, tick_index in enumerate(order):
        refined[tick_index]['is_major'] = bool(
            slots[k] % grid['cadence'] == grid['phase'])
    return refined


def extend_ticks_to_numbers(numbers, ticks, center, max_angle_deg=12.0):
    """検出できていない位置の主目盛りを、格子から計算して補った一覧を返す。"""
    grid = build_tick_grid(numbers, ticks, center, max_angle_deg=max_angle_deg)
    if grid is None:
        return ticks

    # 既に実測の目盛りへ対応できた数字は、重複して合成しない。
    bound_pairs = _bind_number_tick_indices(
        numbers, ticks, center, max_angle_deg, 0.0)
    bound_number_ids = {id(number) for number, _index in bound_pairs}
    max_diff = math.radians(max_angle_deg)
    cx, cy = center
    synthesized_slots = set()
    extended = list(ticks)

    for number in numbers:
        if id(number) in bound_number_ids:
            continue
        predicted = grid['slope'] * float(number['value']) + grid['intercept']
        slot = (int(round((predicted - grid['phase']) / grid['cadence']))
                * grid['cadence'] + grid['phase'])
        if abs(slot - predicted) > grid['cadence'] * 0.75:
            continue

        angle = grid['base_angle'] + slot * grid['period']
        number_angle = math.atan2(number['y'] - cy, number['x'] - cx)
        angle_diff = abs((angle - number_angle + math.pi) % (2 * math.pi) - math.pi)
        # 格子だけではOCR誤読の位置まで正しいとは言えないため、印字位置が
        # 同じ角度にある場合だけ合成する。
        if angle_diff > max_diff:
            continue
        if (slot < grid['min_slot'] - grid['cadence'] * 2 or
                slot > grid['max_slot'] + grid['cadence'] * 2):
            continue
        if slot in synthesized_slots:
            continue

        synthesized_slots.add(slot)
        extended.append({
            'angle': angle,
            'centroid': (cx + grid['radius'] * math.cos(angle),
                         cy + grid['radius'] * math.sin(angle)),
            'line_angle': angle,
            'length': 0.0,
            'is_major': True,
            'synthetic': True,
        })
    return sorted(extended, key=lambda tick: tick['angle'])


def bind_numbers_to_ticks(numbers, ticks, center, max_angle_deg=12.0, major_bonus_deg=4.0):
    """
    各数字を、角度が最も近い目盛り線に対応付ける。
    1つの数字につき対応付ける目盛りは1つだけに絞る
    （そうしないと、1つの数字が近傍の複数の目盛り＝主目盛りと副目盛り数本の
    両方に同時に対応付いてしまい、後段のmin/max選定で「同じ値を持つ候補が
    複数ある」状態になる。この場合どれが選ばれるかは配列順序に依存して
    不定になり、たまたま副目盛りが選ばれて位置が目盛り1本分ずれる原因になる）。
    1つの目盛り線を複数の数字が取り合った場合はスコアが良い方を優先する。

    印字された数字は基本的に主目盛り（is_major）の位置にあるはずなので、
    主目盛りには角度スコアにボーナス（major_bonus_deg）を与えて優先する。

    戻り値: [{'value': float, 'tick': tick_dict, 'angle': float}, ...]
    """
    if not numbers or not ticks:
        return []
    pairs = _bind_number_tick_indices(
        numbers, ticks, center, max_angle_deg, major_bonus_deg)
    return [{'value': n['value'], 'tick': ticks[idx],
             'angle': ticks[idx]['angle']} for n, idx in pairs]


def _longest_monotonic(values, increasing=True):
    """valuesの中で単調な(非減少/非増加)最長部分列のインデックス列を返す。"""
    n = len(values)
    if n == 0:
        return []
    dp = [1] * n
    parent = [-1] * n
    for i in range(n):
        for j in range(i):
            ok = values[j] <= values[i] if increasing else values[j] >= values[i]
            if ok and dp[j] + 1 > dp[i]:
                dp[i] = dp[j] + 1
                parent[i] = j
    end = max(range(n), key=lambda i: dp[i])
    path = []
    while end != -1:
        path.append(end)
        end = parent[end]
    return list(reversed(path))


def _predict_angle_for_value(bound, target_value):
    """
    対応付け済みの(value, tick)ペア群から値と角度の線形関係（1目盛りあたりの
    角度）を推定し、target_valueに対応するはずの角度を予測する。
    複数目盛り分離れたペア（例: 100→150）も、その間の目盛り数で割って
    単位角度に正規化してから平均する（正規化しないと、間隔の広いペアを
    「1目盛り分」として扱ってしまい、予測が大きく狂う）。
    ペアが2件未満、または値が全て同じ場合はNoneを返す。
    """
    by_value = {}
    for b in bound:
        by_value.setdefault(b['value'], b)
    unique_sorted = sorted(by_value.keys())
    if len(unique_sorted) < 2:
        return None

    diffs = [unique_sorted[i + 1] - unique_sorted[i] for i in range(len(unique_sorted) - 1)]
    positive_diffs = [d for d in diffs if d > 0]
    if not positive_diffs:
        return None
    step = min(positive_diffs)

    per_step_angles = []
    for i in range(len(unique_sorted) - 1):
        v1, v2 = unique_sorted[i], unique_sorted[i + 1]
        b1, b2 = by_value[v1], by_value[v2]
        raw_gap = ((b2['angle'] - b1['angle'] + math.pi) % (2 * math.pi)) - math.pi
        n_steps = round((v2 - v1) / step)
        if n_steps <= 0:
            continue
        per_step_angles.append(raw_gap / n_steps)
    if not per_step_angles:
        return None
    angle_per_step = sum(per_step_angles) / len(per_step_angles)

    nearest_value = min(unique_sorted, key=lambda v: abs(v - target_value))
    nearest = by_value[nearest_value]
    n_steps_to_target = round((target_value - nearest_value) / step)
    return nearest['angle'] + n_steps_to_target * angle_per_step


def locate_value_by_extrapolation(bound, ticks, target_value, max_angle_deg=8.0):
    """
    OCRがtarget_value自体を読み落とした場合の最終手段。
    対応付けに成功した他の数字群から目盛りの等間隔性を推定し、
    target_valueがあるはずの角度を予測して、その付近の主目盛りを探す
    （SGR論文等でも使われている「等間隔性から欠測値を推定する」手法）。
    VLMなどで既にtarget_valueの値そのものは分かっている場合にのみ使うこと
    （このAPI自体は値を発見するものではなく、既知の値の位置を探すためのもの）。
    見つかった目盛りの座標(x, y)、見つからなければNoneを返す。
    """
    predicted_angle = _predict_angle_for_value(bound, target_value)
    if predicted_angle is None:
        return None

    best_tick, best_diff = None, math.radians(max_angle_deg)
    for t in ticks:
        if not t['is_major']:
            continue
        diff = abs(((t['angle'] - predicted_angle + math.pi) % (2 * math.pi)) - math.pi)
        if diff < best_diff:
            best_diff = diff
            best_tick = t

    if best_tick is None:
        return None
    return (int(round(best_tick['centroid'][0])), int(round(best_tick['centroid'][1])))


def _synthesize_tick_point(ticks, center, angle):
    """
    angle方向に実在する目盛り線が見つからない場合の最終手段として、
    他の主目盛りの平均半径を使って座標だけを合成する。
    針が目盛りに重なって輪郭ごと検出から漏れている（そもそも候補が
    存在しない）ケースでのみ使う想定。
    """
    cx, cy = center
    major = [t for t in ticks if t['is_major']] or list(ticks)
    if not major:
        return None
    radii = [math.hypot(t['centroid'][0] - cx, t['centroid'][1] - cy) for t in major]
    r = sum(radii) / len(radii)
    return (int(round(cx + r * math.cos(angle))), int(round(cy + r * math.sin(angle))))


def _make_occlusion_check(img, use_vlm=True):
    """
    「針が0の目盛りに重なっているか」をVLMに問い合わせる関数を返す。
    use_vlm=False のときは、再現性を保つため問い合わせを一切行わず False とする。
    呼び出しは重いため、実際に必要になるまで行わず、一度呼んだら
    結果をキャッシュして使い回す（1回の検出につき最大1回だけ問い合わせる）。
    """
    if not use_vlm:
        return lambda: False

    cache = {}

    def check():
        if 'v' not in cache:
            try:
                cache['v'] = vlm_scale_value.check_needle_overlaps_zero(img)
            except Exception:
                cache['v'] = None
        return bool(cache['v'])

    return check


def _resolve_scale_position(img, numbers, ticks, center, bound, value,
                             is_zero=False, occlusion_check=None, exclude_point=None):
    """
    target_valueに対応する目盛り位置を特定する。
    OCRで直接読めていればそれを、読めていなければ等間隔性からの推定
    （locate_value_by_extrapolation）を使い、通常は該当箇所を再OCRして
    実在を確認できた場合のみ採用する（VLMのハルシネーション対策）。

    ただし is_zero=True の場合に限り、再OCRでの確認が失敗しても、
    「針が0の目盛りに重なっている」ことがVLMで確認できていれば、
    見えなくて当然なので確認をスキップしてそのまま採用する。
    さらに、針と目盛りの輪郭が融合して目盛り候補自体が見つからない
    場合は、等間隔性から予測した角度と他の主目盛りの平均半径を使って
    座標を合成する。合成座標の周辺を複数サイズで再OCRし、target_valueを
    実際に確認できた場合だけ採用するため、この経路はVLMに依存しない。

    occlusion_check: 「針が0の目盛りに重なっているか」を返す0引数の関数
    （呼び出しは重いので必要になるまで遅延評価する）。Noneの場合は
    この判定なしで、通常通りの安全側の挙動（確認できなければ採用しない）になる。

    exclude_point: 反対端の位置。同じ目盛りを両端へ使わないよう半目盛り以内を除く。

    戻り値: (座標 or None, 視覚的な裏取りなしに「重なり」を理由として採用したか)
    """
    def available(pt):
        if pt is None or exclude_point is None:
            return pt is not None
        angles = sorted({t['angle'] % (2 * math.pi) for t in ticks})
        gaps = [(b - a) % (2 * math.pi)
                for a, b in zip(angles, angles[1:] + angles[:1])]
        half_tick = median(gaps) / 2 if len(gaps) >= 3 else 0
        angle = math.atan2(pt[1] - center[1], pt[0] - center[0])
        excluded = math.atan2(exclude_point[1] - center[1], exclude_point[0] - center[0])
        difference = abs((angle - excluded + math.pi) % (2 * math.pi) - math.pi)
        return difference > max(half_tick, 1e-6)

    pt = locate_value_on_ticks(numbers, ticks, center, value)
    if available(pt):
        return pt, False

    pt = locate_value_by_extrapolation(bound, ticks, value)
    if available(pt):
        if _verify_label_near_position(img, pt, value):
            return pt, False
        if is_zero and occlusion_check is not None and occlusion_check():
            return pt, True
        return None, False

    if is_zero:
        predicted_angle = _predict_angle_for_value(bound, value)
        if predicted_angle is not None:
            synth = _synthesize_tick_point(ticks, center, predicted_angle)
            if (available(synth) and
                    _verify_label_near_position_multi(img, synth, value)):
                return synth, False
    return None, False


def _verify_label_near_position(img, pt, target_value, radius=60, upscale=4):
    """
    ptの周辺だけを切り出して拡大し、OCRを再実行してtarget_valueに一致する
    数字が実際にそこにあるかを確認する。

    VLMがmin_value/max_valueを誤って報告する（ハルシネーション）ことがあり、
    その値をそのまま信じてOCR＋目盛りの結果を上書きするのは危険なため、
    上書きを許可する前に「本当にその位置にその数字が見えるか」を
    ローカルクロップで再検証する。全体画像では小さすぎて拾えなかった数字も、
    該当箇所だけを拡大することで読み取れることが多い一方、
    実際には存在しない数字はここでも見つからず、誤った上書きを防げる。
    """
    x, y = pt
    h, w = img.shape[:2]
    x0, x1 = max(0, x - radius), min(w, x + radius)
    y0, y1 = max(0, y - radius), min(h, y + radius)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return False

    upscaled = cv2.resize(crop, (crop.shape[1] * upscale, crop.shape[0] * upscale),
                           interpolation=cv2.INTER_CUBIC)
    try:
        local_numbers = read_scale_numbers(upscaled)
    except Exception:
        return False
    return any(abs(n['value'] - target_value) < 1e-6 for n in local_numbers)


def _verify_label_near_position_multi(img, pt, target_value,
                                      radii=(60, 80, 100, 130), upscale=4):
    """
    異なる切り出し半径で局所OCRを順に試し、target_valueを確認できたらTrueを返す。

    文字の位置や大きさの違いにより、適切な半径は画像ごとに異なる。
    既存の単一radius版をそのまま使い、最初に確認できた半径で打ち切る。
    """
    return any(
        _verify_label_near_position(img, pt, target_value,
                                    radius=radius, upscale=upscale)
        for radius in radii
    )


# 計器のフルスケールは、切りの良い値（標準数）から選ばれるのが普通。
# 1, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8 ... に10のべき乗を掛けた値。
# このプロジェクトで扱っている計器も 8 / 10 / 20 / 30 / 60 / 100 / 150 / 400 と、
# すべてこの形に収まっている。
_PLAUSIBLE_FULLSCALE_MANTISSAS = (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0,
                                  6.0, 7.5, 8.0)


def is_plausible_fullscale(value, rel_tol=0.005, *, extra_mantissas=()):
    """
    フルスケールとしてありえる値か（標準数かどうか）を判定する。

    OCRが目盛り線を数字と誤読すると、`1111` のような現実にはあり得ない
    フルスケール値が出ることがある。2026-08-25の実測では、
    20260817_134619.jpg でスケールが 20〜1111 と誤検出され、真値45に対し
    1101.91と読んで引用誤差880%FSを記録していた。**この1枚だけで全体の
    平均引用誤差が16%FSから60%FSへ跳ね上がっていた。**

    ここで弾いた場合、値を捨てるのではなく信頼度を下げる。
    既存のVLMフォールバックに委ねるほうが安全なため。
    """
    if value is None or value <= 0:
        return False
    exponent = math.floor(math.log10(abs(value)))
    mantissa = abs(value) / (10.0 ** exponent)
    for m in _PLAUSIBLE_FULLSCALE_MANTISSAS + extra_mantissas:
        if abs(mantissa - m) <= rel_tol * m:
            return True
    return False


ENABLE_MAX_TICK_EXTENSION = True  # 最大ラベル読み落としの主目盛り補完（評価で切替）
_MAX_EXTENSION_SWEEP_DEG = 300.0  # 補完後の0点→最大の掃引角の上限（丸型は通常270°）
_CONFUSED_WITH_ZERO = '869'  # OCRが「0」と取り違えやすい数字


def _correct_fullscale_digit_confusion(survivors, full_value):
    """最大値が「0」の読み違い（100→108 など）なら、直した値を返す。

    気密試験_昇圧後（JSW実写）で 0, 50, 100 を 0, 50, 108 と読み、
    範囲を0〜108と決めて4.83%FSずれた（2026-12-18）。
    直すのは、最大値が標準数でなく、1桁を0に替えると標準数になり、
    しかも他の数字と等間隔に並ぶときだけにする。
    """
    if full_value is None or is_plausible_fullscale(full_value):
        return None
    if full_value != int(full_value):
        return None
    others = sorted({b['value'] for b in survivors if b['value'] != full_value})
    if len(others) < 2:
        return None
    text = str(int(full_value))
    for i, ch in enumerate(text):
        if ch not in _CONFUSED_WITH_ZERO:
            continue
        candidate = float(text[:i] + '0' + text[i + 1:])
        if candidate <= others[-1] or not is_plausible_fullscale(candidate):
            continue
        values = others + [candidate]
        steps = [b - a for a, b in zip(values, values[1:])]
        if max(steps) - min(steps) <= 0.01 * max(steps):
            return candidate
    return None


ENABLE_MAX_EDGE_RECOVERY = False  # 既定は無効（設計 §0 #4）。評価ツールの --edge-recovery で True にする
_EDGE_LABEL_RING_TOL = 0.15       # 数字ラベルの中心距離の許容（中央値に対する比）
_EDGE_MAX_SWEEP_DEG = 330.0       # 回復した後の 0→max の掃引角の上限


def recover_max_edge_tick(numbers, ticks, center, max_angle_deg=12.0, *,
                          known_min=None, known_max=None):
    """OCRが読めたのに目盛りが欠けて対応付かなかった、max側の端の数字に目盛りを1本だけ合成する。

    外挿はしない（値はOCRが読んだものだけ）。条件を1つでも満たさなければ ticks をそのまま返す。
    known_min / known_max が両方渡された場合は非ゼロ起点に対応し、通常の12度外挿で外れても
    候補が known_max と一致するときに限り OCR ラベル角の内挿照合で救済する。
    """
    if not numbers or not ticks:
        return ticks

    has_known = (known_min is not None and known_max is not None
                 and float(known_max) > float(known_min))
    origin = float(known_min) if has_known else 0.0

    pairs = _bind_number_tick_indices(numbers, ticks, center, max_angle_deg, 4.0)
    bound_values = {float(n['value']) for n, _index in pairs}
    if len(bound_values) < 2:
        return ticks

    values = sorted(bound_values)
    diffs = [values[i + 1] - values[i]
             for i in range(len(values) - 1) if values[i + 1] - values[i] > 0]
    if not diffs:
        return ticks
    step = min(diffs)
    if step <= 0:
        return ticks

    def is_multiple(value):
        ratio = (value - origin) / step
        return abs(ratio - round(ratio)) <= 1e-4

    anchors = [value for value in values if is_multiple(value)]
    if len(anchors) < 2:
        return ticks

    vmax = values[-1]
    bound_ids = {id(n) for n, _index in pairs}
    candidates = [n for n in numbers
                  if id(n) not in bound_ids
                  and float(n['value']) > vmax
                  and is_plausible_fullscale(n['value'], extra_mantissas=(1.6,))
                  and is_multiple(float(n['value']))]
    if has_known:
        known_max_f = float(known_max)
        candidates = [n for n in candidates
                      if abs(float(n['value']) - known_max_f) <= 1e-4]
    if not candidates:
        return ticks

    # 同じ値を2つの箱に分けて読んだ場合に1個と数える。代表はscoreが最大のもの。
    by_value = {}
    for n in candidates:
        key = float(n['value'])
        old = by_value.get(key)
        if old is None or n.get('score', 0.0) > old.get('score', 0.0):
            by_value[key] = n
    if len(by_value) != 1:
        return ticks
    cand_value, cand = next(iter(by_value.items()))

    cx, cy = center
    label_radii = sorted(math.hypot(n['x'] - cx, n['y'] - cy) for n, _index in pairs)
    r_lab = label_radii[len(label_radii) // 2]
    if r_lab <= 0:
        return ticks
    if abs(math.hypot(cand['x'] - cx, cand['y'] - cy) - r_lab) > _EDGE_LABEL_RING_TOL * r_lab:
        return ticks

    anchor_set = set(anchors)
    anchor_pairs = [{'value': float(n['value']), 'angle': ticks[idx]['angle']}
                    for n, idx in pairs if float(n['value']) in anchor_set]
    label_angle = math.atan2(cand['y'] - cy, cand['x'] - cx)

    # 値昇順のアンカー間の符号付き角度差の和から走査方向を決める（CW/CCW両対応）
    ordered_anchors = sorted(anchor_pairs, key=lambda pair: pair['value'])
    signed = 0.0
    for prev, curr in zip(ordered_anchors, ordered_anchors[1:]):
        signed += ((curr['angle'] - prev['angle'] + math.pi) % (2 * math.pi)) - math.pi
    sign = 1.0 if signed >= 0 else -1.0

    predicted = _predict_angle_for_value(anchor_pairs, cand_value)
    extrap_ok = (
        predicted is not None
        and abs((predicted - label_angle + math.pi) % (2 * math.pi) - math.pi)
        <= math.radians(max_angle_deg)
    )
    used_known_interp = False
    if not extrap_ok:
        # 既知範囲の上限と一致する場合に限り、OCRラベル角の内挿照合（0→known_max弧上で中間アンカーが一致するか）を試す。
        if not (has_known and abs(cand_value - float(known_max)) <= 1e-4
                and abs(values[0] - origin) <= 1e-4):
            return ticks
        ocr_anchor_angles = {
            float(n['value']): math.atan2(n['y'] - cy, n['x'] - cx)
            for n, _idx in pairs if float(n['value']) in anchor_set
        }
        low_ocr = ocr_anchor_angles.get(origin)
        if low_ocr is None:
            return ticks
        total_sweep = (sign * (label_angle - low_ocr)) % (2 * math.pi)
        if not (0 < total_sweep <= math.radians(_EDGE_MAX_SWEEP_DEG)):
            return ticks
        span_val = cand_value - origin
        if span_val <= 0:
            return ticks
        for aval, aangle in ocr_anchor_angles.items():
            if abs(aval - origin) <= 1e-4:
                continue
            expected = low_ocr + sign * total_sweep * ((aval - origin) / span_val)
            diff = abs((expected - aangle + math.pi) % (2 * math.pi) - math.pi)
            if diff > math.radians(max_angle_deg):
                return ticks
        used_known_interp = True

    def pair_angle(value):
        for n, idx in pairs:
            if float(n['value']) == value:
                return ticks[idx]['angle']
        return None

    low_angle = pair_angle(values[0])
    high_angle = pair_angle(vmax)
    if low_angle is None or high_angle is None:
        return ticks
    sweep_to_high = (sign * (high_angle - low_angle)) % (2 * math.pi)
    if sweep_to_high <= 0:
        return ticks
    sweep_to_cand = (sign * (label_angle - low_angle)) % (2 * math.pi)
    if not (sweep_to_high < sweep_to_cand <= math.radians(_EDGE_MAX_SWEEP_DEG)):
        return ticks

    tick_radii = sorted(math.hypot(ticks[idx]['centroid'][0] - cx,
                                   ticks[idx]['centroid'][1] - cy)
                        for _n, idx in pairs)
    r_tick = tick_radii[len(tick_radii) // 2]
    recovered = {
        'angle': label_angle,
        'centroid': (cx + r_tick * math.cos(label_angle),
                     cy + r_tick * math.sin(label_angle)),
        'line_angle': label_angle,
        'length': 0.0,
        'is_major': True,
        'synthetic': True,
        'recovered': 'max_edge_known' if used_known_interp else 'max_edge',
        'recovered_step': step,
        'recovered_origin': origin,
    }
    return sorted(list(ticks) + [recovered], key=lambda tick: tick['angle'])


def _is_consistent_recovery(numbers, result, center, max_angle_deg=12.0):
    """救済候補の全採用点が、既存の数字・目盛り格子と整合するか確かめる。"""
    # 圧力計の一般的な1-1.6-2.5-4-6系列も救済時だけ許す。
    # https://www.takashimakeiki.co.jp/en/memori/
    if not is_plausible_fullscale(result['max_value'], extra_mantissas=(1.6,)):
        return False
    ticks = result['ticks']
    grid = build_tick_grid(numbers, ticks, center, max_angle_deg=max_angle_deg)
    if grid is None or len({value for _angle, value in result['calibration']}) < 3:
        return False
    order = _arc_order(ticks)
    slots = _tick_slots(ticks, order)
    slot_of = dict(zip(order, slots))
    for angle, value in result['calibration']:
        index = min(range(len(ticks)), key=lambda i: abs(
            (ticks[i]['angle'] - angle + math.pi) % (2 * math.pi) - math.pi))
        if abs(slot_of[index] - (grid['slope'] * value + grid['intercept'])) > _SLOT_TOLERANCE:
            return False
    return True


def determine_min_max(bound_pairs, min_points=3, n_ocr_unique=None, ticks=None):
    """
    数字が対応付けられた目盛りの集合から、0目盛り・フルスケール目盛りを決定する。

    盤面には数字の並んでいない「隙間」（例: 0とフルスケールの間の未使用区間）が
    あるのが普通なので、角度差が最大の箇所を隙間とみなして円環を1本の直線に開き、
    その上で値が単調に並ぶ最長部分列を求める。これにより、誤読や無関係な数字
    （シリアル番号の一部など）が混入していても外れ値として除外できる。

    n_ocr_unique: OCRが読み取った数字の異なる値の種類数（分かる場合）。
    盤面上の目盛り線検出そのものが一部の領域で失敗していると、
    OCRは正しく数字を読めていても対応付く目盛りが少数に偏り、
    「対応付いた中では辻褄が合っている」ように見えてしまうことがある。
    そこでOCRが読めた値の種類数に対して実際に採用できた値の種類数の
    割合も見て、信頼度判定に使う。

    戻り値: {'zero_pt', 'full_pt', 'min_value', 'max_value', 'n_used', 'n_total'}
             または、対応付けが不十分な場合はNone
    """
    if len(bound_pairs) < min_points:
        return None

    ordered = sorted(bound_pairs, key=lambda b: b['angle'])
    n = len(ordered)
    gaps = []
    for i in range(n):
        a1 = ordered[i]['angle']
        a2 = ordered[(i + 1) % n]['angle']
        gaps.append((a2 - a1) % (2 * math.pi))

    # 最大の隙間1つだけを正解と決め打ちすると、OCRが連続する数字を
    # 複数読み漏らした場合に生じる「見かけ上大きな隙間」に惑わされて、
    # 本来の隙間（フルスケールと0の間）とは違う場所で円を切り開いてしまい、
    # 結果として本来の最小値・最大値の一方を外れ値扱いしてしまうことがある
    # （読み漏れが多いほど誤った隙間が本物と同程度の大きさになりやすい）。
    # そこで隙間が大きい候補を複数試し、単調部分列が最も長くなる
    # （＝最も辻褄が合う）ものを採用する。
    n_candidates = min(n, 5)
    seam_candidates = sorted(range(n), key=lambda i: gaps[i], reverse=True)[:n_candidates]

    best = None
    for seam in seam_candidates:
        linear = ordered[seam + 1:] + ordered[:seam + 1]
        values = [b['value'] for b in linear]
        inc_idx = _longest_monotonic(values, increasing=True)
        dec_idx = _longest_monotonic(values, increasing=False)
        idx = inc_idx if len(inc_idx) >= len(dec_idx) else dec_idx
        if len(idx) < min_points:
            continue
        if best is None or len(idx) > len(best[0]):
            best = (idx, linear)

    if best is None:
        return None
    best_idx, linear = best

    survivors = [linear[i] for i in best_idx]
    zero_pair = min(survivors, key=lambda b: b['value'])
    full_pair = max(survivors, key=lambda b: b['value'])
    if zero_pair['value'] == full_pair['value']:
        return None

    corrected = _correct_fullscale_digit_confusion(survivors, full_pair['value'])
    if corrected is not None:
        original_full = full_pair
        full_pair = dict(full_pair, value=corrected)
        survivors = [full_pair if b is original_full else b for b in survivors]

    n_used = len(survivors)
    n_total = len(bound_pairs)
    # 対応付けできた数字が少ない・採用率が低い場合は、真の0/フルスケールの
    # tickがそもそも候補から漏れている可能性が高く、信頼度が低いとみなす
    is_confident = n_used >= 6 and (n_used / n_total) >= 0.6

    if is_confident and n_ocr_unique:
        # 目盛り線検出が盤面の一部でしか成功していない場合、対応付けできた
        # 値の種類が少数に偏っていても「対応付いた中では辻褄が合う」ため
        # 上のチェックだけでは高信頼と誤判定してしまう。OCRが読めた値のうち
        # 実際に採用できた値の割合が低ければ信頼度を下げる。
        value_coverage = len({b['value'] for b in survivors}) / n_ocr_unique
        is_confident = value_coverage >= 0.5

    # フルスケールが標準数から外れている場合は、OCRが目盛り線を数字と
    # 誤読した可能性が高い。値は捨てず信頼度だけ下げ、VLMフォールバックに委ねる
    if is_confident and not is_plausible_fullscale(full_pair['value']):
        is_confident = False

    # OCRが最小ラベルを読み落としていても、等間隔に並ぶ主目盛りが実在する場合だけ
    # 1本ずつ最小値を補完する。弧の端までは外挿しない。
    if ticks:
        unique_values = sorted({pair['value'] for pair in survivors})
        steps = [unique_values[i + 1] - unique_values[i]
                 for i in range(len(unique_values) - 1)
                 if unique_values[i + 1] > unique_values[i]]
        if steps:
            step = min(steps)
            original_min = zero_pair['value']
            original_span = full_pair['value'] - original_min
            # 元の値幅の50%以内で、かつ数目盛りまでに制限する。
            max_extension_steps = min(3, int(original_span / (2.0 * step)))
            all_observed_non_negative = all(pair['value'] >= 0 for pair in bound_pairs)
            used_tick_points = {
                (int(round(pair['tick']['centroid'][0])),
                 int(round(pair['tick']['centroid'][1])))
                for pair in survivors
            }

            for _index in range(max_extension_steps):
                candidate_value = zero_pair['value'] - step
                if all_observed_non_negative and candidate_value < 0:
                    break
                candidate_pt = locate_value_by_extrapolation(
                    survivors, ticks, candidate_value)
                # 許容角内に既存の対応済み目盛りしかない場合は、候補の主目盛りは
                # 実在しない。既存目盛りの再利用による誤延長を防ぐ。
                if candidate_pt is None or candidate_pt in used_tick_points:
                    break
                zero_pair = {
                    'value': candidate_value,
                    'tick': {'centroid': candidate_pt},
                }
                used_tick_points.add(candidate_pt)

            # 最大ラベルの読み落とし（0〜60 を 0〜40 と決めて針が端に張り付く等）も
            # 同じ条件で1本ずつ補完する（2026-12-18、正面の t60/tneg 系の失敗）。
            if ENABLE_MAX_TICK_EXTENSION:
                # 採用済みの数字の並びから1単位あたりの角度を出し、延長後の
                # 0点→最大の掃引角が _MAX_EXTENSION_SWEEP_DEG を超えるなら延ばさない
                # （0〜150 の計器で、一周回った0付近の目盛りを200と取り違える）。
                obs_sweep = sum((b['angle'] - a['angle']) % (2 * math.pi)
                                for a, b in zip(survivors, survivors[1:]))
                obs_span = abs(survivors[-1]['value'] - survivors[0]['value'])
                rad_per_unit = obs_sweep / obs_span if obs_span else None
                for _index in range(max_extension_steps):
                    candidate_value = full_pair['value'] + step
                    if (rad_per_unit is None or rad_per_unit * (candidate_value - zero_pair['value'])
                            > math.radians(_MAX_EXTENSION_SWEEP_DEG)):
                        break
                    candidate_pt = locate_value_by_extrapolation(
                        survivors, ticks, candidate_value)
                    if candidate_pt is None or candidate_pt in used_tick_points:
                        break
                    full_pair = {
                        'value': candidate_value,
                        'tick': {'centroid': candidate_pt},
                    }
                    used_tick_points.add(candidate_pt)

    return {
        'zero_pt': (int(round(zero_pair['tick']['centroid'][0])),
                    int(round(zero_pair['tick']['centroid'][1]))),
        'full_pt': (int(round(full_pair['tick']['centroid'][0])),
                    int(round(full_pair['tick']['centroid'][1]))),
        'min_value': zero_pair['value'],
        'max_value': full_pair['value'],
        'n_used': n_used,
        'n_total': n_total,
        'is_confident': is_confident,
        'source': 'ocr_tick',
        'needle_overlap_zero': False,
        # 単調部分列に残った中間の目盛り点（角度・値）。T2-1: 両端だけでなく
        # これらも使った区分線形補間で非線形スケールに対応するために使う
        # （meter_reader.compute_reading の calibration_angles 引数）。
        'calibration': [(b['angle'], b['value']) for b in survivors],
    }


def locate_value_on_ticks(numbers, ticks, center, target_value, max_angle_deg=15.0,
                           major_bonus_deg=4.0):
    """
    target_valueに一致する（無ければ最も近い）OCR数字を探し、
    その角度に最も近い目盛り線の座標を返す（主目盛りを優先。理由はbind_numbers_to_ticks参照）。
    近傍に目盛り線が見つからない場合は、数字ラベル自体の座標を返す
    （目盛り線検出が漏れている場合の次善策）。
    見つからなければNone。
    """
    if not numbers:
        return None

    exact = [n for n in numbers if abs(n['value'] - target_value) < 1e-6]
    if exact:
        candidates = exact
    else:
        closest = min(numbers, key=lambda n: abs(n['value'] - target_value))
        if abs(closest['value'] - target_value) > max(1.0, abs(target_value) * 0.05):
            return None
        candidates = [closest]

    cx, cy = center
    max_diff = math.radians(max_angle_deg)
    bonus = math.radians(major_bonus_deg)
    best_pt, best_score = None, max_diff
    fallback_number = candidates[0]

    for n in candidates:
        angle = math.atan2(n['y'] - cy, n['x'] - cx)
        for t in ticks:
            diff = abs(((t['angle'] - angle + math.pi) % (2 * math.pi)) - math.pi)
            if diff >= max_diff:
                continue
            score = diff - bonus if t['is_major'] else diff
            if score < best_score:
                best_score = score
                best_pt = (int(round(t['centroid'][0])), int(round(t['centroid'][1])))

    if best_pt is not None:
        return best_pt
    # 近傍に目盛り線が無い場合は、数字ラベルの位置をそのまま採用する
    return (int(round(fallback_number['x'])), int(round(fallback_number['y'])))


def _run_ocr_tick(img, ticks, center, max_angle_deg, min_points, *, numbered_points_out=None,
                  numbers=None, edge_recovery=None, known_min=None, known_max=None):
    """1つの（前処理済み）画像に対してOCR＋目盛り対応付けを1回実行する。"""
    if numbers is None:
        numbers = read_scale_numbers(img)
    # 長さではなく、数字の位置から主目盛りを決め直してから対応付ける
    ticks = refine_major_ticks_from_numbers(
        numbers, ticks, center, max_angle_deg=max_angle_deg)
    ticks = extend_ticks_to_numbers(
        numbers, ticks, center, max_angle_deg=max_angle_deg)
    # edge_recovery が None のときだけモジュール定数に従う（明示指定はスレッド安全）
    if (ENABLE_MAX_EDGE_RECOVERY if edge_recovery is None else edge_recovery):
        ticks = recover_max_edge_tick(
            numbers, ticks, center, max_angle_deg=max_angle_deg,
            known_min=known_min, known_max=known_max)
    bound = bind_numbers_to_ticks(numbers, ticks, center, max_angle_deg=max_angle_deg)
    known_recovered = next((t for t in ticks if t.get('recovered') == 'max_edge_known'), None)
    if known_recovered is not None:
        r_step = known_recovered['recovered_step']
        r_origin = known_recovered['recovered_origin']
        filtered_bound = [
            b for b in bound
            if abs((float(b['value']) - r_origin) / r_step - round((float(b['value']) - r_origin) / r_step)) <= 1e-4
        ]
        if len(filtered_bound) >= min_points:
            bound = filtered_bound
    n_ocr_unique = len({n['value'] for n in numbers})
    result = determine_min_max(bound, min_points=min_points,
                               n_ocr_unique=n_ocr_unique, ticks=ticks)
    if numbered_points_out is not None:
        pairs = _bind_number_tick_indices(numbers, ticks, center, max_angle_deg, 4.0)
        if known_recovered is not None:
            r_step = known_recovered['recovered_step']
            r_origin = known_recovered['recovered_origin']
            filtered_pairs = [
                (n, idx) for n, idx in pairs
                if abs((float(n['value']) - r_origin) / r_step - round((float(n['value']) - r_origin) / r_step)) <= 1e-4
            ]
            if len(filtered_pairs) >= min_points:
                pairs = filtered_pairs
        numbered_points_out.append({
            'result': result,
            'ticks': ticks,
            'bound': [dict(value=n['value'], angle=ticks[idx]['angle'],
                           score=n.get('score', 0.0),
                           synthetic=ticks[idx].get('synthetic', False))
                      for n, idx in pairs],
        })
    if result is not None:
        # 描画・検証側が同じ主目盛り判定を見られるように添えて返す
        result['ticks'] = ticks
    return result


def _find_agreeing_result(results, center=None):
    """
    複数の（前処理違いの）試行結果のうち、min/maxが一致するものが
    2件以上あれば、採用点数を優先し、明らかな中間値の不整合だけを選び直す。
    どの2件も一致しなければNone（クロスチェック不成立＝信頼できない）。
    """
    groups = {}
    for r in results:
        key = (round(r['min_value'], 3), round(r['max_value'], 3))
        groups.setdefault(key, []).append(r)

    best_group = max(groups.values(), key=len, default=[])
    if len(best_group) < 2:
        return None
    best = max(best_group, key=lambda r: r['n_used'])
    if center is None:
        return best

    def endpoints(result):
        return [math.atan2(result[key][1] - center[1], result[key][0] - center[0])
                for key in ('zero_pt', 'full_pt')]

    def error(result):
        points = result.get('calibration', [])
        span = result['max_value'] - result['min_value']
        if len(points) < 3 or span <= 0:
            return float('inf')
        zero, full = endpoints(result)
        errors = []
        for direction in (1, -1):
            arc = (direction * (full - zero)) % (2 * math.pi)
            if arc > 1e-6:
                errors.append(max(abs((angle - zero - direction * arc *
                                      (value - result['min_value']) / span + math.pi)
                                     % (2 * math.pi) - math.pi) / arc
                                  for angle, value in points))
        return min(errors, default=float('inf'))

    # 非線形を補正しない。端点が近く、全点のずれが弧長の8%以内の既存候補に限る。
    if error(best) > 0.16:
        consistent = [r for r in best_group if error(r) <= 0.08 and all(
            abs((a - b + math.pi) % (2 * math.pi) - math.pi) <= math.radians(12)
            for a, b in zip(endpoints(best), endpoints(r)))]
        if consistent:
            best = max(consistent, key=lambda r: r['n_used'])
    return best


def _scale_attempts(results):
    """GUI・評価ログへ出すため、OCR各試行の要点だけをコピーする。"""
    return [
        {'label': result.get('label', '?'), 'min_value': result['min_value'],
         'max_value': result['max_value'], 'n_used': result['n_used'],
         'n_total': result['n_total']}
        for result in results
    ]


def _range_relation(ocr_data, vlm_data):
    """OCRとVLMの候補範囲が一致しているかを機械判定用の文字列で返す。"""
    if not vlm_data['enabled']:
        return 'disabled'
    if not ocr_data['available'] and not vlm_data['available']:
        return 'no_result'
    if not ocr_data['available']:
        return 'ocr_unavailable'
    if not vlm_data['available']:
        return 'vlm_unavailable'
    if (abs(ocr_data['min_value'] - vlm_data['min_value']) < 1e-6 and
            abs(ocr_data['max_value'] - vlm_data['max_value']) < 1e-6):
        return 'agree'
    return 'disagree'


def _build_scale_diagnostics(results, numbers, ocr_candidate, agreed,
                             vlm_result, use_vlm):
    """OCR・VLMの個別候補と、最終採用判断を追跡する入れ物を作る。"""
    ocr_data = {
        'available': ocr_candidate is not None,
        'stable': agreed is not None,
        'min_value': (ocr_candidate['min_value'] if ocr_candidate is not None else None),
        'max_value': (ocr_candidate['max_value'] if ocr_candidate is not None else None),
        'attempts': _scale_attempts(results),
        'numbers': [dict(number) for number in numbers],
    }
    vlm_data = {
        'enabled': bool(use_vlm),
        'available': vlm_result is not None,
        'min_value': (vlm_result[0] if vlm_result is not None else None),
        'max_value': (vlm_result[1] if vlm_result is not None else None),
    }
    return {
        'ocr': ocr_data,
        'vlm': vlm_data,
        'decision': {
            'relation': _range_relation(ocr_data, vlm_data),
            'fallback_used': False,
            'min_source': None,
            'max_source': None,
            'reason': '',
        },
    }


def _publish_scale_diagnostics(diagnostics, diagnostics_out, result=None):
    """戻り値と、失敗時にも残る呼び出し側のdictへ同じ診断内容を渡す。"""
    if diagnostics_out is not None:
        diagnostics_out.clear()
        diagnostics_out.update(diagnostics)
    if result is not None:
        result['diagnostics'] = diagnostics


def _recheck_primary_scale(img, numbers, ticks, center, max_angle_deg, min_points,
                           expanded_numbers=None, edge_recovery=None):
    """内側の数字列だけを読んだ疑いがある場合、拡大OCRで外側列を確かめる。"""
    if not ticks:
        return None, None, None
    radius = median(math.hypot(t['centroid'][0] - center[0],
                               t['centroid'][1] - center[1]) for t in ticks)
    bands = split_number_bands(numbers, center, radius)
    if not needs_primary_recheck(bands, radius):
        return None, None, None
    diagnostics = {'status': 'retained', 'tick_radius': radius,
                   'original_bands': [dict(radius=b['radius'], values=[n['value'] for n in b['numbers']])
                                      for b in bands]}
    merged = list(numbers)
    try:
        if expanded_numbers is None:
            expanded_numbers = _read_scale_numbers_tiled(img)
        for number in expanded_numbers:
            if not any(old['value'] == number['value'] and
                       math.hypot(old['x'] - number['x'], old['y'] - number['y']) < radius * .04
                       for old in merged):
                merged.append(number)
    except Exception:
        diagnostics['ocr_failed'] = True
        return diagnostics, None, None
    expanded = split_number_bands(merged, center, radius)
    supported = [b for b in expanded if b['supported']]
    diagnostics['expanded_bands'] = [dict(radius=b['radius'], values=[n['value'] for n in b['numbers']])
                                     for b in expanded]
    if not supported:
        return diagnostics, None, None
    primary = supported[-1]
    original_columns = [b for b in bands if len({n['value'] for n in b['numbers']}) >= 2]
    # 半径の小ささだけでは一重盤面を否定できない。別の列を確認できた場合だけ選び直す。
    if len(original_columns) < 2 and primary['radius'] < max(
            b['radius'] for b in original_columns) + radius * .12:
        return diagnostics, None, None
    primary_numbers = primary['numbers']
    attempts = []
    diagnostics['candidate_values'] = [n['value'] for n in primary_numbers]
    try:
        result = _run_ocr_tick(img, ticks, center, max_angle_deg, min_points,
                               numbers=primary_numbers, numbered_points_out=attempts,
                               edge_recovery=edge_recovery)
        if result is not None:
            diagnostics['candidate_range'] = [result['min_value'], result['max_value']]
            if _is_consistent_recovery(primary_numbers, result, center, max_angle_deg):
                diagnostics['status'] = 'selected'
                return diagnostics, result, attempts[0]
    except Exception:
        diagnostics['candidate_failed'] = True
    diagnostics['status'] = 'unverified_outer'
    return diagnostics, None, None


def detect_scale_values(img, ticks, center, max_angle_deg=12.0, min_points=3,
                        use_vlm=True, diagnostics_out=None, *, numbered_points_out=None,
                        edge_recovery=None, known_min=None, known_max=None,
                        precomputed_numbers=None):
    """通常の目盛り同定が失敗した場合だけ、QR板を除いた画像で再試行する。"""
    result = _detect_scale_values(
        img, ticks, center, max_angle_deg, min_points, use_vlm=use_vlm,
        diagnostics_out=diagnostics_out,
        numbered_points_out=numbered_points_out,
        edge_recovery=edge_recovery, known_min=known_min, known_max=known_max,
        precomputed_numbers=precomputed_numbers)
    if result is not None:
        return result
    masked = _mask_qr_for_ocr(img)
    if masked is img:
        return None
    # 成功済みの判定や針・目盛りの座標を変えず、数字OCRの未同定だけを救済する。
    retry_diagnostics = {}
    retry_points = {} if numbered_points_out is not None else None
    result = _detect_scale_values(
        masked, ticks, center, max_angle_deg, min_points, use_vlm=use_vlm,
        diagnostics_out=retry_diagnostics, numbered_points_out=retry_points,
        edge_recovery=edge_recovery, known_min=known_min, known_max=known_max)
    if result is None or not _is_consistent_recovery(
            read_scale_numbers(masked), result, center, max_angle_deg):
        return None
    if diagnostics_out is not None:
        diagnostics_out.update(retry_diagnostics)
    if numbered_points_out is not None:
        numbered_points_out.update(retry_points)
    return result


detect_scale_values._accepts_precomputed_numbers = True


def _detect_scale_values(img, ticks, center, max_angle_deg=12.0, min_points=3,
                         use_vlm=True, diagnostics_out=None, *, numbered_points_out=None,
                         edge_recovery=None, known_min=None, known_max=None,
                         precomputed_numbers=None):
    """
    元画像と、CLAHE（コントラスト強調）を適用した複数のバリアントそれぞれで
    OCR＋目盛り対応付けを行い、min/maxの判定が一致するかをクロスチェックする。

    単一の前処理条件だけでは「対応付いた中では辻褄が合っている」ように見える
    誤った結果を信頼度チェックだけで見抜けないことがある（反射・グレア等で
    目盛り線検出が偏る場合）。前処理条件を変えても同じ答えになるかを見ることで、
    より頑健に信頼性を判定する。

    どの2条件も一致しない場合は、VLMにmin_value/max_valueだけを問い合わせ、
    該当するOCR数字の位置を探して結果を補う。

    複数条件が一致した場合でも、それだけでは安心できない：OCRがある数字
    （典型的には0）をどの前処理条件でも一貫して読み落とすケースでは、
    全条件が「同じ間違い」で一致してしまい、クロスチェックをすり抜ける。
    そのためVLMのmin_value/max_valueとも必ず突き合わせ、食い違う側だけを
    OCR数字の再探索・等間隔性からの推定で補正する。

    呼び出し側が既に検出済みのticks（呼び出し側がどんな前処理を使っていても良い）も
    クロスチェックの候補の1つとして扱う。内部で試す元画像／CLAHE各条件は、
    呼び出し側の前処理設定に関わらず必ずそれぞれ独立に検出し直す
    （呼び出し側の前処理を「元画像」枠に混ぜてしまうと、クロスチェックの
    前提である「独立した複数条件での再現性確認」が崩れてしまうため）。
    """
    variant_images = [img, tick_detect.apply_clahe(img, 1.5), tick_detect.apply_clahe(img, 2.5)]
    # 同一の元画像に対するOCR結果を共有し、input_ticks / original / 後段参照での重複実行を避ける。
    orig_numbers = precomputed_numbers if precomputed_numbers is not None else read_scale_numbers(img)

    results = []
    point_attempts = []
    point_kwargs = {'numbered_points_out': point_attempts} if numbered_points_out is not None else {}
    point_kwargs['edge_recovery'] = edge_recovery
    if known_min is not None and known_max is not None:
        point_kwargs['known_min'] = known_min
        point_kwargs['known_max'] = known_max
    try:
        result = _run_ocr_tick(img, ticks, center, max_angle_deg, min_points,
                               numbers=orig_numbers, **point_kwargs)
        if result is not None:
            result['label'] = 'input_ticks'
            results.append(result)
    except Exception:
        pass

    for label, variant_img in zip(('original', 'clahe1.5', 'clahe2.5'), variant_images):
        try:
            variant_ticks = tick_detect.detect_scale_ticks(variant_img, center)
            var_kwargs = dict(point_kwargs)
            if label == 'original':
                var_kwargs['numbers'] = orig_numbers
            result = _run_ocr_tick(variant_img, variant_ticks, center, max_angle_deg, min_points, **var_kwargs)
        except Exception:
            result = None
        if result is not None:
            result['label'] = label
            results.append(result)

    agreed = _find_agreeing_result(results, center)

    numbers = orig_numbers
    # 範囲未確定時の救済にも、同じ対応付けと格子整合のふるいを通す。
    local_numbers = None
    if not results:
        try:
            local_numbers = _read_scale_numbers_tiled(img)
            result = _run_ocr_tick(img, ticks, center, max_angle_deg, min_points,
                                   numbers=local_numbers, **point_kwargs)
            if result is not None and _is_consistent_recovery(
                    local_numbers, result, center, max_angle_deg):
                result['label'] = 'tiled'
                results.append(result)
                numbers = local_numbers
        except Exception:
            pass
    primary_diagnostics, primary_result, primary_points = _recheck_primary_scale(
        img, numbers, ticks, center, max_angle_deg, min_points, expanded_numbers=local_numbers,
        edge_recovery=edge_recovery)
    if primary_result is not None:
        primary_result.update(source='ocr_tick', is_confident=False, label='primary_band')
        results.append(primary_result)
        primary_result['attempts'] = _scale_attempts(results)
        diagnostics = _build_scale_diagnostics(
            results, numbers, primary_result, None, None, use_vlm)
        diagnostics['primary_scale'] = primary_diagnostics
        diagnostics['decision'].update(min_source='ocr', max_source='ocr',
                                       reason='半径で分離した外側の数字列を格子整合で確認')
        if numbered_points_out is not None:
            numbered_points_out.update(bound=primary_points['bound'], ticks=primary_result['ticks'],
                                       calibration=primary_result['calibration'])
        _publish_scale_diagnostics(diagnostics, diagnostics_out, primary_result)
        return primary_result
    ticks = refine_major_ticks_from_numbers(
        numbers, ticks, center, max_angle_deg=max_angle_deg)
    # --no-vlm ではOllamaの応答状態に結果が左右されないよう、補助判定も使わない。
    vlm_result = vlm_scale_value.read_min_max(img) if use_vlm and primary_diagnostics is None else None

    # 「OCR単独なら何を答えたか」を評価できるよう、VLMで上書きする前の
    # OCR代表候補を保存する。条件間一致が無い場合は対応点が最も多い候補を使う。
    ocr_candidate = agreed if agreed is not None else (
        max(results, key=lambda result: result['n_used']) if results else None)
    if numbered_points_out is not None:
        selected = next((attempt for attempt in point_attempts
                         if ocr_candidate is not None and attempt['result'] is ocr_candidate),
                        max(point_attempts, key=lambda attempt: len(attempt['bound']),
                            default={'bound': [], 'ticks': []}))
        numbered_points_out.update(bound=selected['bound'],
                                   ticks=selected['ticks'],
                                   calibration=(ocr_candidate or {}).get('calibration'))
    diagnostics = _build_scale_diagnostics(
        results, numbers, ocr_candidate, agreed, vlm_result, use_vlm)
    if primary_diagnostics is not None:
        diagnostics['primary_scale'] = primary_diagnostics
        candidate_range = primary_diagnostics.get('candidate_range')
        if primary_diagnostics['status'] == 'unverified_outer' and candidate_range and (
                ocr_candidate is None or candidate_range != [ocr_candidate['min_value'], ocr_candidate['max_value']]):
            diagnostics['decision']['reason'] = '外側の数字列と既存範囲が食い違い、格子整合を確認できない'
            if numbered_points_out is not None:
                numbered_points_out.clear()
            _publish_scale_diagnostics(diagnostics, diagnostics_out)
            return None

    if agreed is not None:
        agreed['is_confident'] = agreed.get('is_confident', False) and primary_diagnostics is None
        agreed['source'] = 'ocr_tick'
        agreed['attempts'] = _scale_attempts(results)
        decision = diagnostics['decision']
        decision['min_source'] = 'ocr'
        decision['max_source'] = 'ocr'

        # OCRで読めた最小値が正でも、針との重なりで0の目盛り線だけが
        # 検出から漏れた可能性がある。VLMの値に頼らず、等間隔性から0の
        # 座標を合成して局所OCRでラベルを確認できた場合だけ補正する。
        # 実在確認に失敗すれば元の判定をそのまま残すため、最小値が0でない
        # 計器を根拠なく0始まりとして扱うことはない。
        if agreed['min_value'] > 0:
            bound = bind_numbers_to_ticks(
                numbers, ticks, center, max_angle_deg=max_angle_deg)
            zero_pt, zero_overlap = _resolve_scale_position(
                img, numbers, ticks, center, bound, 0.0, is_zero=True,
                exclude_point=agreed['full_pt'])
            if zero_pt is not None:
                agreed['zero_pt'] = zero_pt
                agreed['min_value'] = 0.0
                agreed['needle_overlap_zero'] = zero_overlap
                diagnostics['ocr']['min_value'] = 0.0
                diagnostics['decision']['relation'] = _range_relation(
                    diagnostics['ocr'], diagnostics['vlm'])

        if vlm_result is not None:
            # 既に複数条件で一致した結果をVLMの値で上書きするのは、
            # VLMが値を誤って報告する（ハルシネーション）リスクがあるため慎重に行う。
            # OCRが実際にその数字を読めていた場合（locate_value_on_ticks成功）は
            # そのまま信頼するが、等間隔性からの推定（locate_value_by_extrapolation）
            # しか根拠が無い場合は、対象位置をローカルで再OCRして実在を確認できた
            # ときだけ採用する。
            vlm_min, vlm_max = vlm_result
            bound = None
            occlusion_check = _make_occlusion_check(img, use_vlm=use_vlm)
            if abs(agreed['min_value'] - vlm_min) > 1e-6:
                bound = bind_numbers_to_ticks(numbers, ticks, center, max_angle_deg=max_angle_deg)
                pt, overlap = _resolve_scale_position(
                    img, numbers, ticks, center, bound, vlm_min,
                    is_zero=True, occlusion_check=occlusion_check, exclude_point=agreed['full_pt'])
                if pt is not None:
                    agreed['zero_pt'] = pt
                    agreed['min_value'] = vlm_min
                    agreed['needle_overlap_zero'] = overlap
                    decision['min_source'] = 'vlm'
            if abs(agreed['max_value'] - vlm_max) > 1e-6:
                if bound is None:
                    bound = bind_numbers_to_ticks(numbers, ticks, center, max_angle_deg=max_angle_deg)
                pt, _overlap = _resolve_scale_position(
                    img, numbers, ticks, center, bound, vlm_max,
                    is_zero=False, occlusion_check=occlusion_check, exclude_point=agreed['zero_pt'])
                if pt is not None:
                    agreed['full_pt'] = pt
                    agreed['max_value'] = vlm_max
                    decision['max_source'] = 'vlm'

        adopted_vlm = ('vlm' in (decision['min_source'], decision['max_source']))
        decision['fallback_used'] = adopted_vlm
        if adopted_vlm:
            agreed['source'] = 'hybrid'
            adopted_fields = []
            if decision['min_source'] == 'vlm':
                adopted_fields.append('最小値')
            if decision['max_source'] == 'vlm':
                adopted_fields.append('最大値')
            if len(adopted_fields) == 1:
                decision['reason'] = '{}だけVLM候補の位置を確認して採用'.format(
                    adopted_fields[0])
            else:
                decision['reason'] = '最小値と最大値のVLM候補位置を確認して採用'
        elif diagnostics['vlm']['available']:
            if decision['relation'] == 'agree':
                decision['reason'] = 'OCRとVLMが一致したためOCRの対応付け結果を採用'
            else:
                decision['reason'] = 'VLM候補と不一致だが盤面上の位置を確認できず、OCR結果を維持'
        elif diagnostics['vlm']['enabled']:
            decision['reason'] = 'VLM候補を取得できなかったためOCR結果を採用'
        else:
            decision['reason'] = 'VLMを無効化してOCRのみで判定'

        agreed.pop('label', None)
        _publish_scale_diagnostics(diagnostics, diagnostics_out, agreed)
        return agreed

    # 前処理条件間で結果が割れた（不安定）、またはどれも対応付け不足
    if vlm_result is not None:
        min_value, max_value = vlm_result
        bound = bind_numbers_to_ticks(numbers, ticks, center, max_angle_deg=max_angle_deg)
        occlusion_check = _make_occlusion_check(img, use_vlm=use_vlm)

        full_pt, _overlap = _resolve_scale_position(
            img, numbers, ticks, center, bound, max_value,
            is_zero=False, occlusion_check=occlusion_check)
        zero_pt, zero_overlap = _resolve_scale_position(
            img, numbers, ticks, center, bound, min_value,
            is_zero=True, occlusion_check=occlusion_check, exclude_point=full_pt)

        if zero_pt is not None and full_pt is not None:
            result = {
                'zero_pt': zero_pt,
                'full_pt': full_pt,
                'min_value': min_value,
                'max_value': max_value,
                'n_used': 2,
                'n_total': 2,
                'is_confident': True,
                'source': 'vlm',
                'needle_overlap_zero': zero_overlap,
                'ticks': ticks,
                'attempts': [],
            }
            diagnostics['decision'].update({
                'fallback_used': True,
                'min_source': 'vlm',
                'max_source': 'vlm',
                'reason': ('OCRの条件間一致が得られなかったため、'
                           '盤面上の位置を確認できたVLM候補を採用'),
            })
            _publish_scale_diagnostics(diagnostics, diagnostics_out, result)
            return result

    # VLMも失敗した場合、条件間で割れた結果のうち一番マシなものを
    # 「低信頼」として返す（無ければNoneのまま手動選択にフォールバック）
    if results:
        best = max(results, key=lambda r: r['n_used'])
        best['is_confident'] = False
        best['source'] = 'ocr_tick'
        best['attempts'] = _scale_attempts(results)
        diagnostics['decision'].update({
            'fallback_used': False,
            'min_source': 'ocr',
            'max_source': 'ocr',
            'reason': ('OCRの条件間一致が得られず、VLM候補も採用できなかったため、'
                       '対応点が最も多いOCR候補を低信頼で採用'),
        })
        best.pop('label', None)
        _publish_scale_diagnostics(diagnostics, diagnostics_out, best)
        return best
    diagnostics['decision']['relation'] = 'no_result'
    diagnostics['decision']['reason'] = 'OCR・VLMとも採用できる目盛り範囲を得られなかった'
    _publish_scale_diagnostics(diagnostics, diagnostics_out)
    return None
