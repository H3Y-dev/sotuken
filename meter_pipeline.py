"""
GUIを起動せずに、画像1枚からメーターの値までを一気通貫で求めるモジュール。

main_sotuken.py のGUIが順番に呼んでいる処理（盤面のクロップ →
中心点検出 → 目盛り線検出 → 目盛り数値の読み取り → 針の読み取り）を、
ユーザー操作を挟まずに同じ順序で実行する。

GUIは各段階でユーザーに確認を求めるが、ここでは全て自動採用する。
つまりこのモジュールが返す結果は「人が一切手を貸さなかった場合の
自動検出の実力」であり、精度評価にはこの条件が適している。

どの段階で失敗したかを stage に入れて返すので、評価時に
「中心が取れないのか、目盛りが読めないのか、針が見えないのか」を
切り分けられる。
"""
import math

import numpy as np

import meter_reader
import local_reading
import oblique_rectify
import orientation
import pose_detector
import scale_value_detect
import tick_detect
import vlm_scale_value

# 処理段階。失敗した場合、その段階名が結果の stage に入る
STAGE_CENTER = 'center'
STAGE_SCALE = 'scale'
STAGE_NEEDLE = 'needle'
STAGE_OK = 'ok'

# pose の値チェック（§7.2）。ここを超えたら agree=False
POSE_AGREE_FS = 2.5
# pose と古典方式が大きく乖離した場合の確認基準（フルスケール比）。
POSE_REVIEW_FS = 15.0
# pose の中心と古典的な中心の距離の許容（目盛り半径の中央値に対する比）
POSE_NEEDLE_CENTER_TOL = 0.05
_POSE_MODES = ('off', 'check', 'needle', 'fallback')


def _valid_range(min_value, max_value):
    """有限で min < max の数値ペアだけ (min, max) にして返す。それ以外は None。"""
    try:
        lo = float(min_value)
        hi = float(max_value)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)) or not lo < hi:
        return None
    return lo, hi


def _pose_needle_angle(center, ticks, pose_result, result):
    """needle/fallback 用: 古典的な中心から pose の針先を見た角度。条件を満たさなければ None。"""
    if pose_result is None or 'pose' not in result:
        return None
    tip = pose_result.keypoints.get('needle_tip')
    pose_center = pose_result.keypoints.get('center')
    if tip is None or pose_center is None:
        return None
    if tip[2] < pose_detector.KPT_CONF_MIN or pose_center[2] < pose_detector.KPT_CONF_MIN:
        return None
    radii = []
    for tick in ticks or ():
        centroid = tick.get('centroid')
        if centroid is None:
            continue
        radius = math.hypot(centroid[0] - center[0], centroid[1] - center[1])
        if math.isfinite(radius):
            radii.append(radius)
    if not radii:
        return None
    median_r = float(np.median(radii))
    if median_r <= 0:
        return None
    if (math.hypot(pose_center[0] - center[0], pose_center[1] - center[1])
            > POSE_NEEDLE_CENTER_TOL * median_r):
        return None
    angle = math.atan2(tip[1] - center[1], tip[0] - center[0])
    if not math.isfinite(angle):
        return None
    result['pose']['used'] = 'needle'
    return angle


def _finalize_optional(result, pose_result, pose_mode, processed_img, use_vlm, vlm_check,
                       known_range):
    """pose の値チェック・fallback と VLM の範囲チェックを、オプトイン時だけ結果へ足す。"""
    detected = _valid_range(result.get('min_value'), result.get('max_value'))
    range_conflict = (known_range is not None and detected is not None
                      and any(not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
                              for a, b in zip(known_range, detected)))
    if known_range is not None:
        result['known_range_check'] = {
            'registered': list(known_range),
            'detected': list(detected) if detected is not None else None,
            'status': ('unavailable' if detected is None else
                       'conflict' if range_conflict else 'match'),
        }
    if range_conflict:
        # 台帳が誤っている可能性もあるため、どちらを採っても確認を求める。
        result['scale_confident'] = False
    if 'pose' in result:
        entry = result['pose']
        pose_range = known_range or detected
        v_pose = (pose_detector.pose_value(pose_result, pose_range[0], pose_range[1],
                                           cw=entry.get('cw', True))
                  if pose_range is not None else None)
        entry['value'] = v_pose
        # fallback で value を上書きする前に、古典方式の値を退避しておく。
        # 退避しないと pose 値どうしの自己比較になり、diff_fs が常に 0 になる。
        classical_value = result.get('value')
        if (pose_mode == 'fallback' and v_pose is not None
                and (classical_value is None or range_conflict)):
            result['min_value'] = pose_range[0]
            result['max_value'] = pose_range[1]
            result['value'] = v_pose
            result['read_method'] = 'pose'
            result['scale_confident'] = False
            result['stage'] = STAGE_OK
            entry['used'] = 'fallback'
            span = pose_range[1] - pose_range[0]
            if span:
                result['ratio'] = (v_pose - pose_range[0]) / span
        if v_pose is not None and classical_value is not None:
            span = None
            if detected is not None:
                span = abs(detected[1] - detected[0])
            elif pose_range is not None:
                span = abs(pose_range[1] - pose_range[0])
            if span:
                diff = abs(v_pose - classical_value) / span * 100.0
                entry['diff_fs'] = diff
                entry['agree'] = diff <= POSE_AGREE_FS
        # 針角度を pose で置換した場合、最終値は古典値ではない。
        # 置換前の針で求めた全体方式の値と比較する。
        independent_value = (result.get('value_global')
                             if entry.get('used') == 'needle' else classical_value)
        if v_pose is not None and independent_value is not None and pose_range is not None:
            span = pose_range[1] - pose_range[0]
            review_diff = abs(v_pose - independent_value) / span * 100.0
            entry['review_diff_fs'] = review_diff
            if review_diff > POSE_REVIEW_FS:
                result['scale_confident'] = False
        if entry.get('used') == 'needle' and entry.get('agree') is False:
            result['scale_confident'] = False

    if vlm_check and use_vlm:
        vlm_meta = vlm_scale_value.read_scale_meta(processed_img)
        if vlm_meta is None:
            result['vlm_meta'] = {'status': 'unavailable'}
        else:
            detected = _valid_range(result.get('min_value'), result.get('max_value'))
            ratio = None
            if detected is not None and result.get('value') is not None:
                ratio = (result['value'] - detected[0]) / (detected[1] - detected[0])
            divergence = vlm_scale_value.range_divergence_fs(
                ratio,
                detected[0] if detected else None,
                detected[1] if detected else None,
                vlm_meta['min_value'], vlm_meta['max_value'])
            entry = dict(vlm_meta)
            entry['divergence_fs'] = divergence
            entry['alert'] = (divergence is not None
                              and divergence >= vlm_scale_value.DIVERGENCE_ALERT_FS)
            if entry['alert']:
                result['scale_confident'] = False
            result['vlm_meta'] = entry


def _detect_center(img):
    """
    GUIと同じ手順で中心点を決める。
    Hough円検出と目盛り線からの推定を突き合わせ、大きく食い違う場合は
    目盛り線側を採用する（Houghがリベット等を誤検出した場合の対策）。
    """
    h, w = img.shape[:2]

    hough = tick_detect.auto_detect_center(img)
    seed = (hough[0], hough[1]) if hough is not None else (w // 2, h // 2)

    try:
        refined, _ticks = tick_detect.refine_center_iterative(img, seed)
    except Exception:
        refined = None

    if hough is not None and refined is not None:
        shift = math.hypot(refined[0] - hough[0], refined[1] - hough[1])
        if shift > min(h, w) * 0.03:
            return refined, 'corrected'
        return (hough[0], hough[1]), 'hough'
    if hough is not None:
        return (hough[0], hough[1]), 'hough'
    if refined is not None:
        return refined, 'ticks'
    return None, None


def _value_position(result):
    """値が目盛り範囲のどこにあるかを0〜1で返す。決められなければNone。

    例: 0〜150℃の計器で20℃なら0.13。範囲の端に張り付いているかを見るために使う。
    """
    value = result.get('value')
    low = result.get('min_value')
    high = result.get('max_value')
    if value is None or low is None or high is None or high == low:
        return None
    try:
        return (float(value) - float(low)) / (float(high) - float(low))
    except (TypeError, ValueError):
        return None


def _read_quality(result):
    """読み取り結果の確からしさ（向きを変えた2つの結果を比べるための目安）。

    値が目盛り範囲の端に近いほど低く評価する。端に張り付いた値は、向きを
    誤って針が弧の外に出たとき（0や満点への丸め）にも現れるため。
    """
    if result.get('stage') != STAGE_OK:
        return -1.0
    position = _value_position(result)
    if position is None:
        return 0.0
    position = min(1.0, max(0.0, position))
    return min(position, 1.0 - position)


def _value_needs_orientation_recheck(result):
    """向きを疑って読み直すべき結果か。

    値が目盛り範囲の端（0または満点の1%以内）に張り付いている、または読めて
    いないとき。180度を向き誤りすると、針が弧の外に出て端へ丸められる。
    """
    if result.get('stage') != STAGE_OK:
        return True
    position = _value_position(result)
    if position is None:
        return True
    return position <= 0.01 or position >= 0.99


def _retry_with_other_orientation(img, result, read_with_orientation, max_tries=1):
    """向きの判定を誤った可能性があるとき、別の向きで読み直して良い方を返す。

    読み直すのは、向きが0度以外に決まり、かつ値が端に張り付いている（または
    読めていない）ときだけ。読めた数字の件数が多い順に別の向きを試し、結果が
    良くなる場合だけ差し替える。遅くなるのは疑わしい画像に限られる。
    """
    angle = result.get('orientation_angle')
    if angle in (None, 0):
        return result
    if not _value_needs_orientation_recheck(result):
        return result

    counts = result.get('orientation_counts') or {}
    others = [candidate for candidate in (0, 90, 180, 270) if candidate != angle]
    others.sort(key=lambda candidate: (-counts.get(candidate, 0), candidate))

    current_quality = _read_quality(result)
    for candidate in others[:max_tries]:
        try:
            retry = read_with_orientation(candidate)
        except Exception:
            continue
        retry['orientation_retry'] = {'from': angle, 'to': candidate}
        if _read_quality(retry) > current_quality:
            return retry
    return result


def read_meter(img, use_vlm=False, *, local_read=True, local_checks=(), needle_angle='segment',
               rectify=False, rectify_oblique=None, edge_recovery=False,
               pose_model=None, pose_mode='check', vlm_check=False, vlm_crop=False,
               known_min=None, known_max=None):
    """
    画像1枚を自動で読み取る。

    内部で向き補正をやり直すことがある（下の _read_meter_once を参照）。引数と
    戻り値は _read_meter_once と同じ。

    追加: 読み取った値が目盛り範囲の端（0 または満点の近く）に張り付いたとき、
    向きの判定が誤っている可能性があるため、別の向きでもう一度読む。
    結果が良くなる場合だけ、そちらを返す（同一画像を二度読むぶん遅くなるが、
    180度の向き誤りで0に丸められる誤読を防ぐ）。
    """
    result = _read_meter_once(
        img, use_vlm, local_read=local_read, local_checks=local_checks,
        needle_angle=needle_angle, rectify=rectify, rectify_oblique=rectify_oblique,
        edge_recovery=edge_recovery, pose_model=pose_model, pose_mode=pose_mode,
        vlm_check=vlm_check, vlm_crop=vlm_crop, known_min=known_min,
        known_max=known_max)
    return _retry_with_other_orientation(
        img, result,
        lambda angle: _read_meter_once(
            img, use_vlm, local_read=local_read, local_checks=local_checks,
            needle_angle=needle_angle, rectify=rectify, rectify_oblique=rectify_oblique,
            edge_recovery=edge_recovery, pose_model=pose_model, pose_mode=pose_mode,
            vlm_check=vlm_check, vlm_crop=vlm_crop, known_min=known_min,
            known_max=known_max, forced_orientation=angle))


def _read_meter_once(img, use_vlm=False, *, local_read=True, local_checks=(), needle_angle='segment',
                     rectify=False, rectify_oblique=None, edge_recovery=False,
                     pose_model=None, pose_mode='check', vlm_check=False, vlm_crop=False,
                     known_min=None, known_max=None, forced_orientation=None):
    """
    画像1枚を自動で読み取る。

    forced_orientation: 向き補正の結果を固定する（0/90/180/270）。None（既定）なら
             画像から判定する。向きの判定を誤ったときの読み直しに使う。

    use_vlm: Falseにすると、VLM（Ollama）を使う処理をすべて飛ばす。
             VLMはモデルのロード状態で応答が変わることがあるため、測定結果を
             再現可能にして比較したいときは必ずFalseにする。
    local_read: True（既定）のとき、針を挟む隣接目盛り数字2点から読む局所方式を
                使い、全体方式とのクロスチェックや全体方式へのフォールバックを行う。
                Falseにすると従来の全体方式のみで読む。
    rectify: True のとき、向き補正の後に oblique_rectify.rectify で盤面を正円化し、
             processed_img を補正後の画像に差し替える（既定: 無効）。
    rectify_oblique: rectify の別名（None なら無視）。CLI の --rectify-oblique 用。
    edge_recovery: True のとき、その呼び出しだけ max側の端の数字の回復
             （scale_value_detect.recover_max_edge_tick）を有効にする。
             scale_value_detect のグローバル定数は書き換えない（スレッド安全）。
    pose_model: 4点姿勢推定の ONNX パス。None（既定）なら pose の処理を一切しない。
    pose_mode: 'off' | 'check' | 'needle' | 'fallback'（既定: 'check'）。'check' は
             診断のみ、'needle' は針角度を pose に差し替え、'fallback' は値が取れない
             （または既知範囲より縮んだ）ときだけ pose の値を使う（'needle' を含む）。
             pose_model が None のときは指定に関わらず pose を実行しない。
    vlm_check: use_vlm=True のときだけ、VLM に目盛りメタ情報を問い合わせ、範囲の
             食い違い（15%FS以上）で scale_confident を下げる。値は変えない。
    known_min/known_max: QR・台帳から分かっている既知の範囲。pose の値計算に優先使用し、
             pose_mode='fallback' のときの範囲フォールバックにも使う。

    戻り値: dict
        stage        : 'ok' か、失敗した段階名（center / scale / needle）
        value        : 読み取った値（失敗時 None）
        min_value/max_value : 自動検出した目盛りの最小値・最大値
        center, zero_pt, full_pt : 検出した各点
        n_ticks      : 検出した目盛り線の本数
        scale_source : 目盛り数値をどう決めたか（'ocr_tick' / 'vlm' / 'hybrid'）
        scale_diagnostics : OCR・VLMそれぞれの候補値、採用元、フォールバック理由
        cropped      : VLMによる盤面クロップが効いたか
        processed_img : クロップ・向き補正を適用した後の画像。
                        center/zero_pt/full_pt等の座標はこの画像を
                        基準にしている（呼び出し元が渡した元のimgでは
                        ないので、オーバーレイ描画等に座標を使うときは
                        必ずこちらを使うこと）
        オプションを有効にしたときだけ、rectify / pose / vlm_meta が加わる。
    """
    if needle_angle not in ('segment', 'tip'):
        raise ValueError("needle_angle must be 'segment' or 'tip'")
    unsupported_checks = [check for check in local_checks if check not in ('E', 'B')]
    if unsupported_checks:
        raise ValueError(f'unsupported local_checks: {unsupported_checks}')
    if pose_mode not in _POSE_MODES:
        raise ValueError(f'unsupported pose_mode: {pose_mode}')
    if pose_mode in ('needle', 'fallback') and not local_read:
        raise ValueError(f"pose_mode={pose_mode!r} requires local_read=True")
    if rectify_oblique is not None:
        rectify = bool(rectify_oblique)
    known_range = _valid_range(known_min, known_max)
    result = {
        'stage': None,
        'value': None,
        'ratio': None,
        'angle_deg': None,
        'min_value': None,
        'max_value': None,
        'center': None,
        'zero_pt': None,
        'full_pt': None,
        'n_ticks': 0,
        'scale_source': None,
        'scale_confident': None,
        'scale_diagnostics': None,
        'center_source': None,
        'cropped': False,
        'orientation_angle': None,
        'processed_img': None,
        'error': None,
    }
    if local_read or needle_angle != 'segment':
        result.update(value_local=None, value_global=None, read_method='global',
                      cross_check_diff_fs=None, bracket=None,
                      local_checks={check: 'off' for check in 'EBCD'},
                      needle_confidence=None, needle_angle_source=needle_angle)

    # ── 盤面のクロップ（オプトイン。既定オフでVLMクロップの遅延・誤切り出しを避ける） ──
    if use_vlm and vlm_crop:
        try:
            bbox = vlm_scale_value.detect_meter_bbox(img)
            if bbox is not None:
                cropped = tick_detect.crop_with_margin(img, bbox)
                if cropped is not None:
                    img = cropped
                    result['cropped'] = True
        except Exception:
            pass

    # ── 向きの正規化（90度単位の回転を検出して直す） ──
    # 4方向でOCRを試し、一番多く数字が読めた向きを採用する。
    # 採用方向のOCR結果を保持し、正円化で画像が変わらなければ後段へ引き継ぐ。
    orientation_numbers = None
    if forced_orientation is not None:
        # 向きを固定して読み直す（判定を誤ったときの再試行）。OCR結果は引き継がず、
        # 後段にこの画像で読み直させる。
        img = orientation.rotate(img, forced_orientation)
        result['orientation_angle'] = forced_orientation
        result['orientation_forced'] = True
    else:
        try:
            if getattr(orientation.normalize_orientation, '_supports_numbers_cache', False) is True:
                orientation_counts = {}
                img, orientation_angle, _best_count, _zero_count, orientation_numbers = (
                    orientation.normalize_orientation_with_numbers(
                        img, counts_out=orientation_counts))
                result['orientation_counts'] = orientation_counts
            else:
                img, orientation_angle, _best_count, _zero_count = (
                    orientation.normalize_orientation(img))
            result['orientation_angle'] = orientation_angle
        except Exception:
            pass

    # ── 斜め写真の正円化（オプトイン。向き補正の後、processed_img 確定の前） ──
    if rectify:
        try:
            img, rectify_info = oblique_rectify.rectify(img)
            if rectify_info.get('applied'):
                orientation_numbers = None
        except Exception:
            rectify_info = {'applied': False, 'reason': 'error'}
        result['rectify'] = rectify_info

    # クロップ・向き補正が終わった後の画像。以降このimgは書き換わらない
    result['processed_img'] = img

    # ── 姿勢推定（オプトイン。processed_img 基準の座標になる） ──
    pose_result = None
    if pose_model is not None and pose_mode != 'off':
        pose_result, pose_status = pose_detector.detect(img, pose_model)
        result['pose'] = {
            'status': pose_status,
            'score': float(pose_result.score) if pose_result is not None else None,
            'keypoints': ({name: list(pt) for name, pt in pose_result.keypoints.items()}
                          if pose_result is not None else {}),
            'value': None, 'diff_fs': None, 'agree': None, 'used': 'none', 'cw': True,
        }

    def finish(res):
        _finalize_optional(res, pose_result, pose_mode, img, use_vlm, vlm_check, known_range)
        return res

    # ── 中心点 ──
    center, center_source = _detect_center(img)
    result['center_source'] = center_source
    if center is None:
        result['stage'] = STAGE_CENTER
        return finish(result)
    result['center'] = center

    # ── 目盛り線（CLAHEでコントラストを上げてから検出する） ──
    try:
        enhanced = tick_detect.apply_clahe(img, clip_limit=2.0)
        ticks = tick_detect.detect_scale_ticks(enhanced, center)
        if len(ticks) >= 3:
            refined = tick_detect.refine_center_from_ticks(
                ticks, center, img.shape)
            if refined is not None:
                center = refined
                result['center'] = center
    except Exception as e:
        ticks = []
        result['error'] = str(e)
    result['n_ticks'] = len(ticks)

    # ── 目盛りの数値（OCR、必要時のみVLMで補助する） ──
    scale_diagnostics = {}
    numbered_points = {}
    scale_kwargs = {'edge_recovery': True} if edge_recovery else {}
    if edge_recovery and known_min is not None and known_max is not None:
        scale_kwargs['known_min'] = known_min
        scale_kwargs['known_max'] = known_max
    if (orientation_numbers is not None
            and getattr(scale_value_detect.detect_scale_values, '_accepts_precomputed_numbers', False) is True):
        scale_kwargs['precomputed_numbers'] = orientation_numbers
    try:
        scale = scale_value_detect.detect_scale_values(
            img, ticks, center, use_vlm=use_vlm,
            diagnostics_out=scale_diagnostics,
            **scale_kwargs,
            **({'numbered_points_out': numbered_points} if local_read else {}))
    except Exception as e:
        scale = None
        result['error'] = str(e)
    result['scale_diagnostics'] = scale_diagnostics or None

    if local_read or needle_angle != 'segment':
        return finish(_read_optional(img, center, ticks, scale, numbered_points, result,
                                     local_read=local_read, local_checks=local_checks,
                                     needle_angle=needle_angle,
                                     pose_result=pose_result, pose_mode=pose_mode))

    if scale is None:
        result['stage'] = STAGE_SCALE
        return finish(result)

    # 数字の位置から主目盛りを付け直した目盛りが返ってきていれば、
    # そちらを以後の基準にする（描画・検証も同じ判定を見られるようにする）
    if scale.get('ticks'):
        ticks = scale['ticks']
    result['ticks'] = ticks

    result['zero_pt'] = scale['zero_pt']
    result['full_pt'] = scale['full_pt']
    result['min_value'] = scale['min_value']
    result['max_value'] = scale['max_value']
    result['scale_source'] = scale.get('source')
    result['scale_confident'] = scale.get('is_confident')

    # ── 針 ──
    # 目盛りの角度を渡すことで、スケールがどちら回りかを推測せず確定できる。
    # 渡さないと、針がスケール範囲の外を指したときに逆回りの弧に収まって
    # しまい大きく誤読する（meter_reader.arc_ratio のdocstring参照）
    tick_angles = [t['angle'] for t in ticks if 'angle' in t] if ticks else None

    reading = meter_reader.compute_reading(
        img, center, scale['zero_pt'], scale['full_pt'],
        scale['min_value'], scale['max_value'],
        tick_angles=tick_angles,
        calibration_angles=scale.get('calibration'))
    if reading is None:
        result['stage'] = STAGE_NEEDLE
        return finish(result)

    result['value'] = reading['value']
    result['ratio'] = reading['ratio']
    result['angle_deg'] = reading['angle_deg']
    result['stage'] = STAGE_OK
    return finish(result)


def _read_optional(img, center, ticks, scale, numbered_points, result, *,
                   local_read, local_checks=(), needle_angle='segment',
                   pose_result=None, pose_mode='off'):
    """局所方式・針先角度の評価経路。既定経路の結果項目には触れない。"""
    if scale is not None:
        ticks = scale.get('ticks') or ticks
        for key in ('zero_pt', 'full_pt', 'min_value', 'max_value'):
            result[key] = scale[key]
        result['scale_source'] = scale.get('source')
        result['scale_confident'] = scale.get('is_confident')
    result['ticks'] = ticks
    # 目盛り帯までの半径。針がここまで届かない候補（画面の筋など）を棄却する目安。
    scale_radius = None
    if scale is not None:
        ccx, ccy = center
        try:
            zx, zy = scale['zero_pt']
            fx, fy = scale['full_pt']
            scale_radius = max(math.hypot(zx - ccx, zy - ccy),
                               math.hypot(fx - ccx, fy - ccy)) or None
        except (KeyError, TypeError, ValueError):
            # zero_pt/full_pt が座標ペアでない場合（テストの代替データなど）は
            # 半径による棄却を行わない。
            scale_radius = None
    needle = meter_reader.detect_needle(img, center, scale_radius=scale_radius)
    pose_angle = None
    if pose_mode in ('needle', 'fallback'):
        pose_angle = _pose_needle_angle(center, ticks, pose_result, result)
    if needle is None:
        # 古典的な針検出が失敗しても、pose の針角度が取れていれば局所方式で読む。
        if pose_angle is None:
            result['stage'] = STAGE_SCALE if scale is None else STAGE_NEEDLE
            return result
        result['needle_confidence'] = None
        angle = pose_angle
    else:
        result['needle_confidence'] = needle['needle_confidence']
        angle = (needle['angle_tip'] if needle_angle == 'tip'
                 else math.atan2(needle['direction'][1], needle['direction'][0]))
        if pose_angle is not None:
            angle = pose_angle
    tick_angles = [tick['angle'] for tick in ticks if 'angle' in tick]
    if scale is not None and needle is not None:
        reading = meter_reader.compute_reading(
            img, center, scale['zero_pt'], scale['full_pt'],
            scale['min_value'], scale['max_value'], tick_angles=tick_angles or None,
            calibration_angles=scale.get('calibration'), needle_angle=needle_angle, needle=needle)
        if reading is not None:
            result.update(value=reading['value'], value_global=reading['value'],
                          ratio=reading['ratio'], angle_deg=reading['angle_deg'])
    local = None
    if local_read:
        local_angles = [t['angle'] for t in numbered_points.get('ticks', ticks) if 'angle' in t]
        angles = sorted(set(a % math.tau for a in local_angles))
        gaps = np.diff(angles)
        spacing = float(np.median(gaps)) if len(gaps) else None
        local = local_reading.read_local(
            numbered_points.get('bound', []), angle,
            calibration=(numbered_points.get('calibration') or (scale or {}).get('calibration')),
            tick_spacing=spacing, tick_angles=local_angles)
        if local is not None and 'pose' in result:
            # 反時計回りの計器で pose の値計算を合わせるため、局所方式の向きを残す
            result['pose']['cw'] = bool(local.get('cw', True))
        if local is not None and local_checks:
            local, check_statuses = local_reading.check_and_fix_local(
                numbered_points.get('bound', []), angle, local,
                local_checks=local_checks,
                calibration=(numbered_points.get('calibration') or (scale or {}).get('calibration')),
                tick_spacing=spacing, tick_angles=local_angles)
            result['local_checks'] = check_statuses
    if local is not None:
        result.update(value=local['value'], value_local=local['value'],
                      read_method='local', bracket=local['bracket'])
        fixed = 'fixed' in (result.get('local_checks') or {}).values()
        if result['value_global'] is None:
            result['scale_confident'] = False
        else:
            diff = local_reading.cross_check_diff_fs(
                local['value'], result['value_global'],
                result['min_value'] if result['min_value'] is not None else local['min_value'],
                result['max_value'] if result['max_value'] is not None else local['max_value'])
            result['cross_check_diff_fs'] = diff
            if diff is not None and diff > 2.5 and not fixed:
                if (result.get('pose') or {}).get('used') == 'needle':
                    # 針角度を pose に差し替えている場合は、古典針の全体方式へ
                    # 差し戻すと pose の効果が消える。記録と信頼度低下だけ行う。
                    result['scale_confident'] = False
                else:
                    # 大きく食い違ったときはどちらが正しいか決められないため、実績のある
                    # 全体方式の値を採って要確認にする（meter2で誤読38が単調性のふるいを
                    # 抜け、局所方式だけが外れた実例。2026-10-21）
                    result['value'] = result['value_global']
                    result['read_method'] = 'global_flagged'
                    result['scale_confident'] = False
        if fixed:
            result['read_method'] = 'local_fixed'
    result['stage'] = (STAGE_OK if result['value'] is not None
                       else STAGE_SCALE if scale is None else STAGE_NEEDLE)
    return result
