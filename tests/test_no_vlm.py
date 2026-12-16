"""--no-vlm 時にVLMへ問い合わせず、結果を再現できることの回帰テスト。"""
import os
import sys
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import meter_pipeline


class TestNoVlmRegression(unittest.TestCase):

    def test_reading_the_same_image_twice_without_vlm_is_reproducible(self):
        image_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'eval', 'images', 'meter1.png')
        img = cv2.imdecode(np.fromfile(image_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(img)

        # --no-vlm の再現性は、内部の補助処理からもVLMを呼ばないことが前提になる。
        with mock.patch('vlm_scale_value.read_min_max') as read_min_max:
            with mock.patch(
                    'vlm_scale_value.check_needle_overlaps_zero') as check_overlap:
                first = meter_pipeline.read_meter(img, use_vlm=False)
                second = meter_pipeline.read_meter(img, use_vlm=False)

        self.assertEqual(0, read_min_max.call_count)
        self.assertEqual(0, check_overlap.call_count)
        for key in ('stage', 'n_ticks', 'min_value', 'max_value', 'value'):
            self.assertEqual(first[key], second[key], key)

    def test_default_use_vlm_is_false_and_vlm_crop_is_opt_in(self):
        """既定の read_meter は VLM を呼ばず、use_vlm=True でも vlm_crop=False ならクロップしない。"""
        img = np.zeros((64, 64, 3), dtype=np.uint8)
        with mock.patch('vlm_scale_value.detect_meter_bbox') as mock_bbox, \
             mock.patch('vlm_scale_value.read_min_max') as mock_mm, \
             mock.patch('orientation.normalize_orientation', return_value=(img, 0, 0, 0)), \
             mock.patch('meter_pipeline._detect_center', return_value=(None, 'none')):
            meter_pipeline.read_meter(img)
            self.assertEqual(mock_bbox.call_count, 0)
            self.assertEqual(mock_mm.call_count, 0)

            meter_pipeline.read_meter(img, use_vlm=True)
            self.assertEqual(mock_bbox.call_count, 0)

            meter_pipeline.read_meter(img, use_vlm=True, vlm_crop=True)
            self.assertEqual(mock_bbox.call_count, 1)

    def test_orientation_ocr_numbers_are_reused_in_scale_detection(self):
        """向き判定で得た元画像のOCR結果が目盛り検出へ引き継がれ、重複OCRしない。"""
        img = np.zeros((64, 64, 3), dtype=np.uint8)
        fake_nums = [{'value': 0.0, 'cx': 10, 'cy': 50, 'score': 0.99}]
        with mock.patch('orientation.scale_value_detect.read_scale_numbers', return_value=fake_nums) as mock_ocr, \
             mock.patch('meter_pipeline._detect_center', return_value=((32, 32), 'circle')), \
             mock.patch('tick_detect.apply_clahe', side_effect=lambda im, *a, **k: im.copy()), \
             mock.patch('tick_detect.detect_scale_ticks', return_value=[]), \
             mock.patch('scale_value_detect._run_ocr_tick', return_value=None) as mock_run_ocr, \
             mock.patch('scale_value_detect._read_scale_numbers_tiled', return_value=[]), \
             mock.patch('scale_value_detect._recheck_primary_scale', return_value=(None, None, None)), \
             mock.patch('scale_value_detect._mask_qr_for_ocr', side_effect=lambda im: im):
            meter_pipeline.read_meter(img, use_vlm=False)

        # 向き判定の4方向のみ（後段の元画像OCRは再利用されるため増えない）
        self.assertEqual(mock_ocr.call_count, 4)
        # input_ticks と original には precomputed の fake_nums が渡されている
        passed_numbers = [call.kwargs.get('numbers') for call in mock_run_ocr.call_args_list]
        self.assertGreaterEqual(sum(n is fake_nums for n in passed_numbers), 2)

    def test_rectify_applied_clears_orientation_ocr_cache(self):
        """正円化（rectify）で画像が変わった場合は向き判定のOCR結果を使い回さない。"""
        img = np.zeros((64, 64, 3), dtype=np.uint8)
        warped = np.ones((64, 64, 3), dtype=np.uint8)
        fake_nums = [{'value': 0.0, 'cx': 10, 'cy': 50, 'score': 0.99}]
        with mock.patch('orientation.scale_value_detect.read_scale_numbers', return_value=fake_nums), \
             mock.patch('oblique_rectify.rectify', return_value=(warped, {'applied': True})), \
             mock.patch('meter_pipeline._detect_center', return_value=((32, 32), 'circle')), \
             mock.patch('tick_detect.apply_clahe', side_effect=lambda im, *a, **k: im.copy()), \
             mock.patch('tick_detect.detect_scale_ticks', return_value=[]), \
             mock.patch('scale_value_detect.detect_scale_values', return_value=None) as mock_detect:
            meter_pipeline.read_meter(img, use_vlm=False, rectify=True)

        self.assertEqual(mock_detect.call_count, 1)
        self.assertNotIn('precomputed_numbers', mock_detect.call_args.kwargs)


if __name__ == '__main__':
    unittest.main()
