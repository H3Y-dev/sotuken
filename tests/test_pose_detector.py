import json
import math
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import pose_detector
from tools.pose_train import eval_keypoints

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "gauge_pose.onnx"


class _FakeNode:
    def __init__(self, name, shape):
        self.name = name
        self.shape = shape


class _FakeSession:
    def __init__(self, output_tensor, *, in_shape=(1, 3, 640, 640), out_shape=None,
                 n_inputs=1, n_outputs=1, run_error=None):
        self._output = output_tensor
        self._in_shape = in_shape
        if out_shape is None and output_tensor is not None:
            out_shape = tuple(output_tensor.shape)
        self._out_shape = out_shape
        self._n_inputs = n_inputs
        self._n_outputs = n_outputs
        self._run_error = run_error
        self.calls = []

    def get_inputs(self):
        return [_FakeNode(f"images_{i}", self._in_shape) for i in range(self._n_inputs)]

    def get_outputs(self):
        return [_FakeNode(f"output_{i}", self._out_shape) for i in range(self._n_outputs)]

    def run(self, output_names, input_feed):
        self.calls.append((output_names, input_feed))
        if self._run_error is not None:
            raise self._run_error
        return [self._output]


def _make_yolo_output(rows):
    """(N, 17) の候補群から YOLO 出力形式 (1, 17, N) float32 を作る。"""
    if not rows:
        return np.zeros((1, 17, 0), dtype=np.float32)
    arr = np.asarray(rows, dtype=np.float32)
    return arr.T[np.newaxis, :, :]


def _kpts_from_angles(cx, cy, r, zero_deg, full_deg, tip_deg, conf=0.95):
    def pt(deg):
        rad = math.radians(deg)
        return (cx + r * math.cos(rad), cy + r * math.sin(rad), conf)

    return {
        "center": (cx, cy, conf),
        "zero_pt": pt(zero_deg),
        "full_pt": pt(full_deg),
        "needle_tip": pt(tip_deg),
    }


class PoseDetectorTest(unittest.TestCase):
    def setUp(self):
        pose_detector._session.cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.addCleanup(pose_detector._session.cache_clear)
        self.dummy_model = Path(self.tmpdir.name) / "dummy.onnx"
        self.dummy_model.write_bytes(b"fake-onnx")

    def _patch_ort(self, session_factory):
        fake_ort = types.SimpleNamespace(InferenceSession=session_factory)
        return patch.dict(sys.modules, {"onnxruntime": fake_ort})

    def test_constants_and_lazy_onnxruntime_import(self):
        self.assertEqual(pose_detector.KPT_NAMES, ("center", "zero_pt", "full_pt", "needle_tip"))
        # pose_detector を onnxruntime 無しの環境で import できること（make_dataset.py 用契約）
        with patch.dict(sys.modules, {"onnxruntime": None}):
            sys.modules.pop("pose_detector", None)
            import pose_detector as reloaded
            self.assertEqual(reloaded.KPT_NAMES, ("center", "zero_pt", "full_pt", "needle_tip"))

    def test_letterbox_landscape_and_channel_order(self):
        img = np.zeros((480, 1280, 3), dtype=np.uint8)
        img[:, :] = (10, 20, 30)  # B=10, G=20, R=30
        blob, scale, pad = pose_detector._letterbox(img, 640)

        self.assertEqual(blob.shape, (1, 3, 640, 640))
        self.assertEqual(blob.dtype, np.float32)
        self.assertAlmostEqual(scale, 0.5)
        self.assertEqual(pad, (0.0, 200.0))

        # 余白（上端・下端）は 114 / 255
        expected_pad = np.float32(114.0 / 255.0)
        self.assertAlmostEqual(float(blob[0, 0, 0, 0]), float(expected_pad), places=5)
        self.assertAlmostEqual(float(blob[0, 1, 639, 639]), float(expected_pad), places=5)

        # 中央領域は BGR -> RGB 変換されていること
        self.assertAlmostEqual(float(blob[0, 0, 320, 320]), 30.0 / 255.0, places=5)
        self.assertAlmostEqual(float(blob[0, 1, 320, 320]), 20.0 / 255.0, places=5)
        self.assertAlmostEqual(float(blob[0, 2, 320, 320]), 10.0 / 255.0, places=5)

    def test_letterbox_portrait(self):
        img = np.zeros((1000, 500, 3), dtype=np.uint8)
        blob, scale, pad = pose_detector._letterbox(img, 640)
        self.assertEqual(blob.shape, (1, 3, 640, 640))
        self.assertAlmostEqual(scale, 0.64)
        self.assertEqual(pad, (160.0, 0.0))

    def test_detect_selects_best_row_and_inverts_coordinates(self):
        # 入力画像 1280x960 -> S=640 で scale=0.5, pad=(0, 80)
        img = np.zeros((960, 1280, 3), dtype=np.uint8)

        # 元画像での正解値: bbox=(200, 100, 1000, 900) -> cx=600, cy=500, w=800, h=800
        # S=640空間: cx=300, cy=330, w=400, h=400
        low_row = [100, 100, 50, 50, 0.30] + [100, 100, 0.5] * 4
        best_row = [
            300.0, 330.0, 400.0, 400.0, 0.92,
            320.0, 320.0, 0.99,  # center -> orig (640, 480)
            220.0, 420.0, 0.95,  # zero_pt -> orig (440, 680)
            420.0, 420.0, 0.96,  # full_pt -> orig (840, 680)
            320.0, 220.0, 0.97,  # needle_tip -> orig (640, 280)
        ]
        sess = _FakeSession(_make_yolo_output([low_row, best_row]))
        seen_calls = []

        def factory(path, providers=None):
            seen_calls.append((path, providers))
            return sess

        with self._patch_ort(factory):
            res, status = pose_detector.detect(img, self.dummy_model)

        self.assertEqual(status, "ok")
        self.assertIsNotNone(res)
        self.assertEqual(seen_calls, [(str(self.dummy_model), ["CPUExecutionProvider"])])
        self.assertAlmostEqual(res.score, 0.92, places=5)
        self.assertEqual(res.bbox, (200.0, 100.0, 1000.0, 900.0))
        self.assertEqual(res.keypoints["center"][:2], (640.0, 480.0))
        self.assertEqual(res.keypoints["zero_pt"][:2], (440.0, 680.0))
        self.assertEqual(res.keypoints["full_pt"][:2], (840.0, 680.0))
        self.assertEqual(res.keypoints["needle_tip"][:2], (640.0, 280.0))
        self.assertAlmostEqual(res.keypoints["center"][2], 0.99, places=5)

    def test_detect_reads_dynamic_input_size_from_session(self):
        img = np.zeros((320, 320, 3), dtype=np.uint8)
        row = [160.0, 160.0, 200.0, 200.0, 0.85] + [160.0, 160.0, 0.9] * 4
        sess = _FakeSession(_make_yolo_output([row]), in_shape=(1, 3, 320, 320))

        with self._patch_ort(lambda path, providers=None: sess):
            res, status = pose_detector.detect(img, self.dummy_model)

        self.assertEqual(status, "ok")
        self.assertEqual(sess.calls[0][1]["images_0"].shape, (1, 3, 320, 320))
        self.assertEqual(res.bbox, (60.0, 60.0, 260.0, 260.0))

    def test_detect_no_detection_when_below_threshold_or_empty(self):
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        low_row = [320.0, 320.0, 100.0, 100.0, pose_detector.BOX_CONF_MIN - 0.01] + [320.0, 320.0, 0.9] * 4
        for out in (_make_yolo_output([low_row]), _make_yolo_output([])):
            pose_detector._session.cache_clear()
            sess = _FakeSession(out)
            with self._patch_ort(lambda path, providers=None, s=sess: s):
                res, status = pose_detector.detect(img, self.dummy_model)
            self.assertIsNone(res)
            self.assertEqual(status, "no_detection")

    def test_detect_model_missing(self):
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        for bad_path in (None, "", Path(self.tmpdir.name) / "missing.onnx"):
            res, status = pose_detector.detect(img, bad_path)
            self.assertIsNone(res)
            self.assertEqual(status, "model_missing")

    def test_detect_corrupt_or_incompatible_model(self):
        img = np.zeros((100, 100, 3), dtype=np.uint8)

        # 1) broken ONNX file (InferenceSession throws)
        def broken_factory(path, providers=None):
            raise RuntimeError("InvalidProtobuf")

        with self._patch_ort(broken_factory):
            res, status = pose_detector.detect(img, self.dummy_model)
        self.assertIsNone(res)
        self.assertEqual(status, "model_incompatible")

        # 2) incompatible shapes / input-output counts
        bad_sessions = [
            _FakeSession(np.zeros((1, 17, 10), dtype=np.float32), in_shape=(1, 1, 640, 640)),
            _FakeSession(np.zeros((1, 17, 10), dtype=np.float32), in_shape=(1, 3, 640, 480)),
            _FakeSession(np.zeros((1, 5, 10), dtype=np.float32), in_shape=(1, 3, 640, 640)),
            _FakeSession(np.zeros((1, 10, 17), dtype=np.float32), in_shape=(1, 3, 640, 640)),
            _FakeSession(np.zeros((1, 17, 10), dtype=np.float32), n_outputs=2),
        ]
        for sess in bad_sessions:
            pose_detector._session.cache_clear()
            with self._patch_ort(lambda path, providers=None, s=sess: s):
                res, status = pose_detector.detect(img, self.dummy_model)
            self.assertIsNone(res)
            self.assertEqual(status, "model_incompatible")

    def test_detect_runtime_error_never_raises(self):
        sess = _FakeSession(
            np.zeros((1, 17, 1), dtype=np.float32),
            run_error=RuntimeError("inference failed"),
        )
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        with self._patch_ort(lambda path, providers=None: sess):
            res, status = pose_detector.detect(img, self.dummy_model)
        self.assertIsNone(res)
        self.assertEqual(status, "runtime_error")

        # 無効画像も例外を出さず runtime_error
        pose_detector._session.cache_clear()
        good_sess = _FakeSession(_make_yolo_output([]))
        with self._patch_ort(lambda path, providers=None: good_sess):
            res, status = pose_detector.detect(np.array([], dtype=np.uint8), self.dummy_model)
        self.assertIsNone(res)
        self.assertEqual(status, "runtime_error")

    def test_pose_value_known_angles_cw_and_ccw(self):
        # 270度スパン（zero=135°, full=45°, cw=True）: -90°(上) が 50%、-135°(左上) が 33.33%
        for tip_deg, expected in ((135.0, 0.0), (202.5, 25.0), (-90.0, 50.0), (45.0, 100.0)):
            res = pose_detector.PoseResult(
                bbox=(0.0, 0.0, 100.0, 100.0),
                score=0.9,
                keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, tip_deg),
            )
            val = pose_detector.pose_value(res, 0.0, 100.0, cw=True)
            self.assertIsNotNone(val)
            self.assertAlmostEqual(val, expected, places=5)

        # 反時計回り（zero=45°, full=135°, cw=False）: -90°(上) が 50%
        res_ccw = pose_detector.PoseResult(
            bbox=(0.0, 0.0, 100.0, 100.0),
            score=0.9,
            keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 45.0, 135.0, -90.0),
        )
        self.assertAlmostEqual(pose_detector.pose_value(res_ccw, -10.0, 90.0, cw=False), 40.0, places=5)

    def test_pose_value_confidence_and_warn6_range_guards(self):
        # 1点でも KPT_CONF_MIN 未満なら None
        kpts = _kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, -90.0, conf=0.9)
        kpts["needle_tip"] = (kpts["needle_tip"][0], kpts["needle_tip"][1], pose_detector.KPT_CONF_MIN - 0.01)
        low_res = pose_detector.PoseResult(bbox=(0.0, 0.0, 100.0, 100.0), score=0.9, keypoints=kpts)
        self.assertIsNone(pose_detector.pose_value(low_res, 0.0, 100.0))

        # WARN-6: 0点直前（135° - 2.7° = 132.3° -> r = -0.01）は 2π に折り返さず微小負として許容
        near_zero = pose_detector.PoseResult(
            bbox=(0.0, 0.0, 100.0, 100.0),
            score=0.9,
            keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, 132.3),
        )
        val_zero = pose_detector.pose_value(near_zero, 0.0, 100.0, cw=True)
        self.assertIsNotNone(val_zero)
        self.assertAlmostEqual(val_zero, -1.0, places=4)

        # full 側微小超過（45° + 2.7° -> r = 1.01 <= 1.05）は許容
        near_full = pose_detector.PoseResult(
            bbox=(0.0, 0.0, 100.0, 100.0),
            score=0.9,
            keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, 47.7),
        )
        val_full = pose_detector.pose_value(near_full, 0.0, 100.0, cw=True)
        self.assertIsNotNone(val_full)
        self.assertAlmostEqual(val_full, 101.0, places=4)

        # 許容範囲外（-0.05 未満 / 1.05 超）は None
        far_before_zero = pose_detector.PoseResult(
            bbox=(0.0, 0.0, 100.0, 100.0),
            score=0.9,
            keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, 115.0),  # -20/270 = -0.074
        )
        self.assertIsNone(pose_detector.pose_value(far_before_zero, 0.0, 100.0, cw=True))

        far_after_full = pose_detector.PoseResult(
            bbox=(0.0, 0.0, 100.0, 100.0),
            score=0.9,
            keypoints=_kpts_from_angles(50.0, 50.0, 30.0, 135.0, 45.0, 65.0),  # 290/270 = 1.074
        )
        self.assertIsNone(pose_detector.pose_value(far_after_full, 0.0, 100.0, cw=True))

    @unittest.skipUnless(MODEL_PATH.is_file(), "models/gauge_pose.onnx is not present")
    def test_real_onnx_model_outputs_probabilities_in_unit_interval(self):
        img = np.full((480, 640, 3), 200, dtype=np.uint8)
        res, status = pose_detector.detect(img, MODEL_PATH)
        self.assertIn(status, ("ok", "no_detection"))
        if status == "ok":
            self.assertIsNotNone(res)
            self.assertGreaterEqual(res.score, 0.0)
            self.assertLessEqual(res.score, 1.0)
            for name in pose_detector.KPT_NAMES:
                conf = res.keypoints[name][2]
                self.assertGreaterEqual(conf, 0.0)
                self.assertLessEqual(conf, 1.0)

    def test_eval_keypoints_japanese_path_and_aggregation(self):
        jp_dir = Path(self.tmpdir.name) / "日本語画像"
        jp_dir.mkdir(parents=True, exist_ok=True)
        img_front = jp_dir / "正面_01.png"
        img_oblique = jp_dir / "斜め_01.png"

        ok1, buf1 = cv2.imencode(".png", np.zeros((200, 200, 3), dtype=np.uint8))
        ok2, buf2 = cv2.imencode(".png", np.zeros((200, 200, 3), dtype=np.uint8))
        self.assertTrue(ok1 and ok2)
        buf1.tofile(str(img_front))
        buf2.tofile(str(img_oblique))

        gt_entries = [
            {
                "image": str(img_front),
                "category": "正面",
                "condition": {"category": "正面", "camera_yaw": 0},
                "min_value": 0.0,
                "max_value": 100.0,
                "true_value": 50.0,
                "points": {
                    "center": [100.0, 100.0],
                    "zero_pt": [100.0 - 50.0 * math.sqrt(0.5), 100.0 + 50.0 * math.sqrt(0.5)],
                    "full_pt": [100.0 + 50.0 * math.sqrt(0.5), 100.0 + 50.0 * math.sqrt(0.5)],
                    "needle_tip": [100.0, 50.0],
                    "numbered_ticks": [{"value": 0, "x": 64.64, "y": 135.36}],
                },
            },
            {
                "image": str(img_oblique),
                "category": "斜め",
                "condition": {"category": "斜め", "camera_yaw": 15},
                "min_value": 0.0,
                "max_value": 100.0,
                "true_value": 50.0,
                "points": {
                    "center": [100.0, 100.0],
                    "zero_pt": [100.0 - 50.0 * math.sqrt(0.5), 100.0 + 50.0 * math.sqrt(0.5)],
                    "full_pt": [100.0 + 50.0 * math.sqrt(0.5), 100.0 + 50.0 * math.sqrt(0.5)],
                    "needle_tip": [100.0, 50.0],
                    "numbered_ticks": [],
                },
            },
        ]

        gt_path = jp_dir / "正解.json"
        gt_path.write_text(json.dumps(gt_entries, ensure_ascii=False), encoding="utf-8")

        pred_exact = pose_detector.PoseResult(
            bbox=(40.0, 40.0, 160.0, 160.0),
            score=0.95,
            keypoints=_kpts_from_angles(100.0, 100.0, 50.0, 135.0, 45.0, -90.0),
        )
        with patch.object(pose_detector, "detect", return_value=(pred_exact, "ok")):
            loaded = eval_keypoints.load_gt_entries(gt_path)
            report = eval_keypoints.evaluate_dataset(loaded, self.dummy_model, gt_dir=gt_path.parent)

        overall = report["summary"]["overall"]
        self.assertEqual(overall["total"], 2)
        self.assertEqual(overall["detected"], 2)
        self.assertEqual(overall["within_2_5_fs_count"], 2)
        self.assertAlmostEqual(overall["within_2_5_fs_rate"], 100.0, places=5)
        self.assertAlmostEqual(overall["angle_err_deg"]["median"], 0.0, places=5)
        self.assertAlmostEqual(overall["kpt_px"]["needle_tip"]["median"], 0.0, places=5)
        self.assertIn("斜め(yaw<=30)", report["summary"]["subsets"])
        self.assertEqual(report["summary"]["subsets"]["斜め(yaw<=30)"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
