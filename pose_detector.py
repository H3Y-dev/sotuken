"""ONNX Runtime CPU による計器盤面・4点キーポイント推論モジュール。"""

from __future__ import annotations

from dataclasses import dataclass
import functools
import math
import os
from typing import Any

import cv2
import numpy as np

KPT_NAMES = ('center', 'zero_pt', 'full_pt', 'needle_tip')
BOX_CONF_MIN = 0.25
KPT_CONF_MIN = 0.50
POSE_RATIO_MIN = -0.05
POSE_RATIO_MAX = 1.05

_LETTERBOX_PAD_VALUE = 114


@dataclass(frozen=True)
class PoseResult:
    bbox: tuple[float, float, float, float]               # x1, y1, x2, y2（入力画像の画素）
    score: float
    keypoints: dict[str, tuple[float, float, float]]     # 名前 -> (x, y, conf)


@functools.lru_cache(maxsize=4)
def _session(model_path: str) -> Any:
    """CPUExecutionProvider 固定で ONNX 推論セッションを生成・キャッシュする。"""
    import onnxruntime as ort

    return ort.InferenceSession(model_path, providers=['CPUExecutionProvider'])


def _is_valid_pos_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, np.integer)) and int(val) > 0


def _validate_session(sess: Any) -> tuple[str, str, int] | None:
    """入力 [1, 3, S, S] と出力 [1, 17, N] を検証し、(in_name, out_name, S) を返す。"""
    inputs = sess.get_inputs()
    outputs = sess.get_outputs()
    if len(inputs) != 1 or len(outputs) != 1:
        return None

    in_shape = inputs[0].shape
    out_shape = outputs[0].shape
    if len(in_shape) != 4 or in_shape[0] != 1 or in_shape[1] != 3:
        return None
    h, w = in_shape[2], in_shape[3]
    if not _is_valid_pos_int(h) or w != h:
        return None

    if len(out_shape) != 3 or out_shape[0] != 1 or out_shape[1] != 17:
        return None
    n_det = out_shape[2]
    if n_det is not None and not isinstance(n_det, str):
        if isinstance(n_det, bool) or not isinstance(n_det, (int, np.integer)) or int(n_det) < 0:
            return None

    return inputs[0].name, outputs[0].name, int(h)


def _to_bgr(img_bgr: np.ndarray) -> np.ndarray | None:
    if not isinstance(img_bgr, np.ndarray) or img_bgr.size == 0:
        return None
    if img_bgr.ndim == 2:
        return cv2.cvtColor(img_bgr, cv2.COLOR_GRAY2BGR)
    if img_bgr.ndim == 3 and img_bgr.shape[2] == 3:
        return img_bgr
    if img_bgr.ndim == 3 and img_bgr.shape[2] == 4:
        return cv2.cvtColor(img_bgr, cv2.COLOR_BGRA2BGR)
    return None


def _letterbox(img_bgr: np.ndarray, size: int) -> tuple[np.ndarray, float, tuple[float, float]]:
    """縦横比を保って size×size にレターボックス変換し、(NCHW float32, scale, (pad_x, pad_y)) を返す。"""
    h, w = img_bgr.shape[:2]
    scale = min(size / w, size / h)
    new_w = max(1, min(size, int(round(w * scale))))
    new_h = max(1, min(size, int(round(h * scale))))

    resized = cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    pad_x = (size - new_w) // 2
    pad_y = (size - new_h) // 2

    canvas = np.full((size, size, 3), _LETTERBOX_PAD_VALUE, dtype=np.uint8)
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = resized

    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    chw = np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32) / 255.0
    return chw[np.newaxis, ...], float(scale), (float(pad_x), float(pad_y))


def _postprocess(
    out: np.ndarray,
    scale: float,
    pad: tuple[float, float],
) -> tuple[PoseResult | None, str]:
    """モデル出力 (1, 17, N) から最良1件を取り出し、入力画像座標へ逆変換する。"""
    if out.ndim != 3 or out.shape[0] != 1 or out.shape[1] != 17:
        return None, 'model_incompatible'
    if out.shape[2] == 0:
        return None, 'no_detection'

    preds = out[0].T  # (N, 17)
    # ponytail: 1枚に複数のメーターが写る場合は NMS（numpy で20行程度）を足す
    scores = preds[:, 4]
    finite_mask = np.isfinite(scores)
    if not np.any(finite_mask):
        return None, 'no_detection'

    safe_scores = np.where(finite_mask, scores, -np.inf)
    best_idx = int(np.argmax(safe_scores))
    best_score = float(safe_scores[best_idx])
    if best_score < BOX_CONF_MIN:
        return None, 'no_detection'

    row = preds[best_idx]
    if not np.all(np.isfinite(row)):
        return None, 'runtime_error'

    pad_x, pad_y = pad
    cx, cy, bw, bh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
    x1 = (cx - bw / 2.0 - pad_x) / scale
    y1 = (cy - bh / 2.0 - pad_y) / scale
    x2 = (cx + bw / 2.0 - pad_x) / scale
    y2 = (cy + bh / 2.0 - pad_y) / scale

    keypoints: dict[str, tuple[float, float, float]] = {}
    for idx, name in enumerate(KPT_NAMES):
        base = 5 + idx * 3
        kx = (float(row[base]) - pad_x) / scale
        ky = (float(row[base + 1]) - pad_y) / scale
        kv = float(row[base + 2])
        keypoints[name] = (kx, ky, kv)

    return PoseResult(bbox=(x1, y1, x2, y2), score=best_score, keypoints=keypoints), 'ok'


def detect(img_bgr: np.ndarray, model_path: str | os.PathLike[str] | None) -> tuple[PoseResult | None, str]:
    """status: 'ok' | 'model_missing' | 'model_incompatible' | 'no_detection' | 'runtime_error'。
    例外は外に出さない。"""
    try:
        if not model_path:
            return None, 'model_missing'
        path_str = os.fspath(model_path)
        if not os.path.isfile(path_str):
            return None, 'model_missing'
    except Exception:
        return None, 'model_missing'

    try:
        sess = _session(path_str)
    except FileNotFoundError:
        return None, 'model_missing'
    except Exception:
        return None, 'model_incompatible'

    try:
        meta = _validate_session(sess)
        if meta is None:
            return None, 'model_incompatible'
        in_name, out_name, input_size = meta

        bgr = _to_bgr(img_bgr)
        if bgr is None:
            return None, 'runtime_error'

        blob, scale, pad = _letterbox(bgr, input_size)
        outputs = sess.run([out_name], {in_name: blob})
        if not outputs:
            return None, 'runtime_error'
        out = np.asarray(outputs[0])
        return _postprocess(out, scale, pad)
    except Exception:
        return None, 'runtime_error'


def pose_value(result: PoseResult | None, min_value: float, max_value: float, *, cw: bool = True) -> float | None:
    """4点すべての conf が KPT_CONF_MIN 以上のときだけ、pose の中心のまわりの角度の比から値を出す。"""
    if result is None or min_value is None or max_value is None:
        return None
    try:
        min_f = float(min_value)
        max_f = float(max_value)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(min_f) and math.isfinite(max_f)):
        return None

    pts: dict[str, tuple[float, float]] = {}
    for name in KPT_NAMES:
        pt = result.keypoints.get(name)
        if pt is None or len(pt) < 3:
            return None
        x, y, conf = float(pt[0]), float(pt[1]), float(pt[2])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(conf)):
            return None
        if conf < KPT_CONF_MIN:
            return None
        pts[name] = (x, y)

    cx, cy = pts['center']
    zx, zy = pts['zero_pt']
    fx, fy = pts['full_pt']
    tx, ty = pts['needle_tip']
    if (
        math.hypot(zx - cx, zy - cy) <= 1e-6
        or math.hypot(fx - cx, fy - cy) <= 1e-6
        or math.hypot(tx - cx, ty - cy) <= 1e-6
    ):
        return None

    two_pi = 2.0 * math.pi
    sign = 1.0 if cw else -1.0
    theta_zero = math.atan2(zy - cy, zx - cx)
    theta_full = math.atan2(fy - cy, fx - cx)
    theta_tip = math.atan2(ty - cy, tx - cx)

    span = (sign * (theta_full - theta_zero)) % two_pi
    if span <= 1e-6:
        return None

    offset = (sign * (theta_tip - theta_zero)) % two_pi
    dead_mid = (span + two_pi) / 2.0
    # 0点直前の微小な負ズレが 2π 付近へ折り返って範囲外・満尺側扱いになるのを防ぐ
    if offset > dead_mid:
        ratio = (offset - two_pi) / span
    else:
        ratio = offset / span

    if ratio < POSE_RATIO_MIN or ratio > POSE_RATIO_MAX:
        return None
    return min_f + ratio * (max_f - min_f)
