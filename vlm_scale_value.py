"""
Ollama経由のQwen3-VLに「このメーターの最小値・最大値は何か」だけを尋ねるモジュール。

以前の実装ではVLMに座標（クロック位置やピクセル座標）まで答えさせていたが、
VLMは画像全体を見た意味理解（盤面に書かれた数字が何か）は得意な一方、
精密な位置推定は苦手なことが分かっている。そのため、ここでは値の意味理解だけを
VLMに任せ、実際の位置はOCR＋目盛り線検出（scale_value_detect / tick_detect）側で
特定する役割分担にしている。
"""

import base64
import io
import json
import math
import re
import time

import cv2
from PIL import Image

MODEL_NAME = 'qwen3-vl:4b-instruct'


def _chat_with_retry(ollama, retries=1, retry_wait=1.5, **kwargs):
    """
    ollama.chat()を呼び、失敗したら少し待って1回だけ再試行する。

    このPCはGPU(8GB)を多数のデスクトップアプリ（ブラウザ・チャットアプリ等）と
    共有しており、その瞬間の空きVRAMが変動するため、Ollamaのモデル読み込みが
    cudaMallocのOOMで断続的に失敗することが分かっている（環境要因で、
    こちら側のコードでは根本的には避けられない）。多くは一過性の競合なので、
    一呼吸置いて再試行するだけで通ることが多い。
    """
    last_error = None
    for attempt in range(retries + 1):
        try:
            return ollama.chat(**kwargs)
        except Exception as e:
            last_error = e
            if attempt < retries:
                time.sleep(retry_wait)
    raise last_error


def check_availability():
    """
    Ollama・Qwen3-VLモデルが利用可能かを簡易チェックする。

    read_min_max()等は失敗時に理由を問わず一律Noneを返す設計
    （呼び出し側は「OCRだけで十分だった」のか「VLMが使えなかった」のか
    区別できない）。自動検出全体が失敗したときにこの関数で原因を
    切り分けられるようにしておく（例: Ollama未起動、モデル未取得、
    パッケージ未インストールなど、環境ごとに原因が異なるため）。

    戻り値: (True, "") 利用可能な場合。(False, "理由") 利用できない場合。
    """
    try:
        import ollama
    except ImportError:
        return False, "ollamaパッケージが見つかりません（pip install ollama が必要）"

    try:
        models = ollama.list()
    except Exception as e:
        return False, f"Ollamaサーバーに接続できません（起動していない可能性）: {e}"

    names = [m.model for m in models.models]
    if not any(n == MODEL_NAME or n.startswith(MODEL_NAME.split(':')[0] + ':') for n in names):
        return False, f"モデル{MODEL_NAME}が見つかりません（ollama pull {MODEL_NAME} が必要）"

    return True, ""


def read_min_max(img):
    """
    メーター画像から最小値・最大値をVLMに問い合わせる。
    失敗時（Ollama未起動、応答不正など）はNoneを返す。
    """
    try:
        import ollama

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        max_side = 512
        if max(h, w) > max_side:
            scale = max_side / max(h, w)
            rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)))

        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format='JPEG', quality=85)
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        prompt = (
            "Look at this analog meter image. "
            "What is the minimum labeled value and the maximum labeled value on its scale? "
            "Respond with JSON only, no explanation:\n"
            '{"min_value": <number>, "max_value": <number>}'
        )

        # 通常版のQwen3-VLは思考モデルで、回答前に内部推論トークンを消費する
        # （think=Falseでもゼロにはならない）。num_predictが小さいと
        # 推論だけで使い切り、肝心のJSON本文が空になってしまうため、
        # 余裕を持たせている。現在使っている-instruct版は思考しないので
        # この心配は無いが、通常版に戻しても壊れないよう余裕は残しておく。
        res = _chat_with_retry(
            ollama,
            model=MODEL_NAME,
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [img_b64],
            }],
            think=False,
            options={'num_predict': 200, 'num_ctx': 2048}
        )

        match = re.search(r'\{.*?\}', res.message.content, re.DOTALL)
        if not match:
            return None
        data = json.loads(match.group())
        if not all(k in data for k in ('min_value', 'max_value')):
            return None

        min_value = float(data['min_value'])
        max_value = float(data['max_value'])
        if min_value == max_value:
            return None
        return (min_value, max_value)

    except Exception:
        return None


def check_needle_overlaps_zero(img):
    """
    針が0（最小値）の目盛り・数字に重なっていて隠れているかをVLMに問い合わせる。

    これは座標ではなく「見た目としてそう見えるか」という意味判断なので、
    モジュールdocstringの役割分担（精密な位置推定は苦手／意味理解は得意）に合う。
    針が0の目盛りを覆っていると、OCR・目盛り線検出のどちらも0の位置を
    見落としがちで、かつ見落としの再検証（該当箇所を再OCRして実在確認する
    仕組み）も同じ理由で必ず失敗してしまう。そのため「見えなくて当然」と
    判断できる根拠として、この問い合わせ結果を使う。

    判定不能・失敗時はNoneを返す（呼び出し側は判定不能として扱い、
    通常通り視覚的な裏取りを要求する＝安全側に倒す）。
    """
    try:
        import ollama

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        max_side = 512
        if max(h, w) > max_side:
            scale = max_side / max(h, w)
            rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)))

        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format='JPEG', quality=85)
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        prompt = (
            "Look at this analog meter image. Its needle/pointer is currently "
            "indicating some value on the scale. "
            "Is the needle pointing at or very close to the zero (minimum) tick mark, "
            "such that the needle itself visually overlaps or covers the zero tick "
            "mark and/or its printed number label, making the zero mark hard to see "
            "clearly? "
            "Respond with JSON only, no explanation:\n"
            '{"overlaps_zero": <true or false>}'
        )

        res = _chat_with_retry(
            ollama,
            model=MODEL_NAME,
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [img_b64],
            }],
            think=False,
            options={'num_predict': 150, 'num_ctx': 2048}
        )

        match = re.search(r'\{.*?\}', res.message.content, re.DOTALL)
        if not match:
            return None
        data = json.loads(match.group())
        if 'overlaps_zero' not in data:
            return None
        return bool(data['overlaps_zero'])

    except Exception:
        return None


def detect_meter_bbox(img):
    """
    画像中のアナログメーター盤面のおおまかな矩形領域をVLMに問い合わせる。

    「精密な1点の位置」ではなく「盤面を過不足なく含む大まかな矩形」を
    答えさせるタスクなので、VLMの精密な位置推定が苦手という弱点の
    影響を受けにくい（多少ズレてもクロップ時に余白を持たせれば吸収できる）。
    背景の模様・文字・他の物体が中心検出や目盛り検出を誤らせることがあるため、
    このbboxで画像をクロップしてから以降の処理を行う目的で使う。

    戻り値: (x0, y0, x1, y1) を画像幅/高さに対する0.0-1.0の正規化座標で返す。
    失敗時、または矩形が極端に小さい/画像全体に近い場合はNoneを返す。
    """
    try:
        import ollama

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        max_side = 512
        if max(h, w) > max_side:
            scale = max_side / max(h, w)
            rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)))

        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format='JPEG', quality=85)
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        prompt = (
            "Look at this image. It contains an analog gauge/meter "
            "(a circular or arc-shaped dial with a needle and a numbered scale). "
            "Find the bounding box that tightly contains the entire gauge face "
            "(the dial, its numbers, and its outer rim/bezel), excluding "
            "surrounding background. "
            "Respond with JSON only, no explanation:\n"
            '{"x0": <left>, "y0": <top>, "x1": <right>, "y1": <bottom>}\n'
            "All values are fractions of image width/height in range 0.0-1.0."
        )

        res = _chat_with_retry(
            ollama,
            model=MODEL_NAME,
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [img_b64],
            }],
            think=False,
            options={'num_predict': 200, 'num_ctx': 2048}
        )

        match = re.search(r'\{.*?\}', res.message.content, re.DOTALL)
        if not match:
            return None
        data = json.loads(match.group())
        if not all(k in data for k in ('x0', 'y0', 'x1', 'y1')):
            return None

        x0, y0, x1, y1 = (float(data[k]) for k in ('x0', 'y0', 'x1', 'y1'))
        if not all(0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)):
            return None
        if x1 <= x0 or y1 <= y0:
            return None

        # 極端に小さい、または画像全体に近い（=検出できていない）矩形は信頼しない
        area = (x1 - x0) * (y1 - y0)
        if area < 0.05 or area > 0.98:
            return None

        return (x0, y0, x1, y1)

    except Exception:
        return None


def read_min_max_with_positions(img):
    """
    最小値・最大値に加えて、その目盛り線の位置（正規化座標）もVLMに問い合わせる。

    これはOCR＋目盛り線対応付け方式との精度比較のために用意したもので、
    通常の運用では read_min_max() ＋ scale_value_detect側の位置特定を使う方針。
    モジュールdocstringの通り、VLMは精密な位置推定が苦手なことが分かっているため、
    ここで得られる座標をそのまま本番の位置決めに使うことは推奨しない。

    失敗時はNoneを返す。
    戻り値: {'zero_pt': (x, y), 'full_pt': (x, y), 'min_value': float, 'max_value': float}
    """
    try:
        import ollama

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        max_side = 512
        if max(h, w) > max_side:
            scale = max_side / max(h, w)
            rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)))

        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format='JPEG', quality=85)
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        prompt = (
            "Look at this analog meter image. "
            "Find the exact tick mark for the minimum (zero) value and the exact tick "
            "mark for the maximum (full-scale) value. "
            "Respond with JSON only, no explanation:\n"
            "{\n"
            '  "min_value": <minimum scale number>,\n'
            '  "max_value": <maximum scale number>,\n'
            '  "zero_point": [<x>, <y>],\n'
            '  "full_point": [<x>, <y>]\n'
            "}\n"
            "x and y are the position of the tick mark itself (not the number label), "
            "as fractions of image width/height in range 0.0-1.0. "
            "x=0.0 is the left edge, x=1.0 is the right edge, "
            "y=0.0 is the top edge, y=1.0 is the bottom edge."
        )

        res = _chat_with_retry(
            ollama,
            model=MODEL_NAME,
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [img_b64],
            }],
            think=False,
            options={'num_predict': 250, 'num_ctx': 2048}
        )

        match = re.search(r'\{.*?\}', res.message.content, re.DOTALL)
        if not match:
            return None
        data = json.loads(match.group())
        if not all(k in data for k in ('min_value', 'max_value', 'zero_point', 'full_point')):
            return None

        min_value = float(data['min_value'])
        max_value = float(data['max_value'])
        if min_value == max_value:
            return None

        zx, zy = float(data['zero_point'][0]), float(data['zero_point'][1])
        fx, fy = float(data['full_point'][0]), float(data['full_point'][1])
        if not all(0.0 <= v <= 1.0 for v in (zx, zy, fx, fy)):
            return None

        orig_h, orig_w = img.shape[:2]
        zero_pt = (int(round(zx * (orig_w - 1))), int(round(zy * (orig_h - 1))))
        full_pt = (int(round(fx * (orig_w - 1))), int(round(fy * (orig_h - 1))))

        return {
            'zero_pt': zero_pt,
            'full_pt': full_pt,
            'min_value': min_value,
            'max_value': max_value,
        }

    except Exception:
        return None


VLM_OPTIONS = {'temperature': 0, 'seed': 42, 'num_predict': 200, 'num_ctx': 2048}
DIVERGENCE_ALERT_FS = 15.0


def _encode_image_b64(img):
    """画像を長辺512px以下に縮小し、JPEG(quality=85)のbase64文字列へ変換する。"""
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    max_side = 512
    if max(h, w) > max_side:
        scale = max_side / max(h, w)
        rgb = cv2.resize(rgb, (int(w * scale), int(h * scale)))

    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, format='JPEG', quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _parse_strict_number(value):
    """boolを除外し、有限な数値(int/float)だけをfloatで返す。不正時はNone。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _parse_strict_bool(value):
    """bool型そのものだけを許可する（\"false\"や1の誤認を防ぐ）。"""
    return value if isinstance(value, bool) else None


def read_scale_meta(img) -> dict | None:
    """
    メーター画像から目盛りのメタ情報だけをVLMに問い合わせる（針が指す値は聞かない）。

    戻り値: {'min_value': float, 'max_value': float, 'unit': str | None,
            'dual_scale': bool, 'max_pointer': bool}。
    失敗時（未接続・タイムアウト・不正JSON・型不正・min==max）は None を返す。
    """
    try:
        if img is None or getattr(img, 'size', 0) == 0:
            return None
        import ollama

        img_b64 = _encode_image_b64(img)
        prompt = (
            "Look at this analog meter image. "
            "Identify only the scale metadata on the dial face: "
            "the minimum labeled scale value, the maximum labeled scale value, "
            "the measurement unit printed on the dial (or null if none), "
            "whether the dial has dual scales (two different numeric scales), "
            "and whether the gauge has a secondary max-hold/peak-hold pointer. "
            "Respond with JSON only, no explanation:\n"
            '{"min_value": <number>, "max_value": <number>, '
            '"unit": "<string or null>", '
            '"dual_scale": <true|false>, "max_pointer": <true|false>}'
        )

        res = _chat_with_retry(
            ollama,
            model=MODEL_NAME,
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [img_b64],
            }],
            think=False,
            options=dict(VLM_OPTIONS),
        )

        msg = res.get('message') if isinstance(res, dict) else getattr(res, 'message', None)
        content = msg.get('content') if isinstance(msg, dict) else getattr(msg, 'content', None)
        if not isinstance(content, str):
            return None

        match = re.search(r'\{.*?\}', content, re.DOTALL)
        if not match:
            return None
        data = json.loads(match.group())
        if not isinstance(data, dict):
            return None
        if not all(k in data for k in ('min_value', 'max_value', 'unit', 'dual_scale', 'max_pointer')):
            return None

        min_value = _parse_strict_number(data['min_value'])
        max_value = _parse_strict_number(data['max_value'])
        if min_value is None or max_value is None or min_value == max_value:
            return None

        unit = data['unit']
        if unit is not None:
            if not isinstance(unit, str):
                return None
            unit = unit.strip() or None

        dual_scale = _parse_strict_bool(data['dual_scale'])
        max_pointer = _parse_strict_bool(data['max_pointer'])
        if dual_scale is None or max_pointer is None:
            return None

        return {
            'min_value': min_value,
            'max_value': max_value,
            'unit': unit,
            'dual_scale': dual_scale,
            'max_pointer': max_pointer,
        }

    except Exception:
        return None


def range_divergence_fs(ratio, ocr_min, ocr_max, vlm_min, vlm_max) -> float | None:
    """
    同じ針の比 ratio を、OCR の範囲と VLM の範囲で値に直したときの差（OCR の幅に対する %FS）。

    幅が0か、入力に None（または非数値・bool・非有限値）があれば None を返す。
    """
    parsed = [
        _parse_strict_number(v)
        for v in (ratio, ocr_min, ocr_max, vlm_min, vlm_max)
    ]
    if any(v is None for v in parsed):
        return None
    ratio_f, ocr_min_f, ocr_max_f, vlm_min_f, vlm_max_f = parsed

    ocr_span = ocr_max_f - ocr_min_f
    vlm_span = vlm_max_f - vlm_min_f
    if ocr_span == 0.0 or vlm_span == 0.0:
        return None

    ocr_value = ocr_min_f + ratio_f * ocr_span
    vlm_value = vlm_min_f + ratio_f * vlm_span
    return abs(ocr_value - vlm_value) / abs(ocr_span) * 100.0
