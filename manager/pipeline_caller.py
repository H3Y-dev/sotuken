import os
from typing import Any, Dict, Optional
import cv2
import numpy as np

import meter_pipeline


# リポジトリには含めない（配布するときはモデルのライセンスを確認する）
DEFAULT_POSE_MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'models', 'gauge_pose.onnx')


def execute_pipeline(image_path: str, use_vlm: bool = False, *, known_min=None,
                     known_max=None, pose_model=None) -> Dict[str, Any]:
    """
    画像ファイルパスを受け取り、meter_pipeline.read_meter を実行して結果を返す。
    日本語パス等に対応するため cv2.imdecode を使用。
    ファイルが存在しない場合や画像として読み込めない場合は failure 情報を返す。
    """
    if not os.path.exists(image_path):
        return {
            "stage": "image_not_found",
            "value": None,
            "error": f"Image file not found: {image_path}",
        }

    try:
        # Windowsの日本語パス対応
        img = cv2.imdecode(np.fromfile(image_path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception as e:
        return {
            "stage": "image_unreadable",
            "value": None,
            "error": f"Failed to decode image: {str(e)}",
        }

    if img is None:
        return {
            "stage": "image_unreadable",
            "value": None,
            "error": "cv2.imdecode returned None",
        }

    try:
        options = {}
        # 起動引数を変えられない受信経路でも、明示設定されたモデルを使う。
        # 指定が無ければ models/gauge_pose.onnx を使い、それも無ければ pose を起動しない。
        pose_model = pose_model or os.environ.get('METER_POSE_MODEL')
        if not pose_model and os.path.isfile(DEFAULT_POSE_MODEL):
            pose_model = DEFAULT_POSE_MODEL
        if known_min is not None and known_max is not None:
            options.update(known_min=known_min, known_max=known_max)
        if pose_model:
            options.update(pose_model=pose_model,
                           pose_mode='fallback' if known_min is not None and known_max is not None else 'check')
        result = meter_pipeline.read_meter(img, use_vlm=use_vlm, **options)
        return result
    except Exception as e:
        return {
            "stage": "pipeline_error",
            "value": None,
            "error": str(e),
        }
