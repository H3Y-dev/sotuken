"""Unit tests for tools/pose_train/{gen_train_set,make_dataset,check_leakage}.py."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.pose_train import check_leakage, gen_train_set, make_dataset


def _write_dummy_png(path: Path, width: int = 160, height: int = 120, pattern: str = "gradient") -> None:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    if pattern == "gradient":
        x = np.linspace(0, 255, width, dtype=np.uint8)
        img[:, :, 0] = x
        img[:, :, 1] = 128
        img[:, :, 2] = 255 - x
        cv2.line(img, (width // 2, 10), (width // 2, height - 10), (255, 255, 255), 3)
    else:
        img[:, :] = (40, 80, 120)
    ok, encoded = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("Failed to encode test PNG")
    encoded.tofile(str(path))


def _sample_points(cx: float = 640.0, cy: float = 480.0) -> dict:
    return {
        "center": [cx, cy],
        "zero_pt": [cx - 200.0, cy + 200.0],
        "full_pt": [cx + 200.0, cy + 200.0],
        "needle_tip": [cx - 120.0, cy - 150.0],
        "numbered_ticks": [
            {"value": 0, "x": cx - 200.0, "y": cy + 200.0},
            {"value": 50, "x": cx - 200.0, "y": cy - 200.0},
            {"value": 100, "x": cx + 200.0, "y": cy - 200.0},
            {"value": 150, "x": cx + 200.0, "y": cy + 200.0},
        ],
    }


def _find_frame_id_for_blur(want_blur: bool) -> str:
    for i in range(500):
        fid = f"p150_v2_y0p0_normal_a{i:03d}"
        is_blur, _ = gen_train_set.should_apply_blur(fid)
        if is_blur == want_blur:
            return fid
    raise AssertionError("Could not find frame ID matching blur expectation")


class TestGenTrainSet(unittest.TestCase):
    def test_plan_constraints_and_distributions(self):
        eval_apps = {
            (270, "white", "sans", "arrow", "black", "inside", "brass"),
            (240, "white", "sans", "counterweight", "red", "outside", "black"),
        }
        plan = gen_train_set.build_generation_plan(eval_apps)
        self.assertEqual(len(plan), 900)

        # 10計器 × 90枚ずつ
        meter_counts = {}
        for item in plan:
            meter_counts[item["meter_key"]] = meter_counts.get(item["meter_key"], 0) + 1
        self.assertEqual(set(meter_counts.keys()), set(gen_train_set.METER_KEYS))
        self.assertTrue(all(c == 90 for c in meter_counts.values()))

        # seed が 2000..9999 の連続通し番号で重複なし
        seeds = [item["seed"] for item in plan]
        self.assertEqual(seeds, list(range(2000, 2900)))

        # 評価側の値・斜めカメラ・外観と重ならない
        for item in plan:
            self.assertNotIn(item["value_percent"], gen_train_set.EVAL_VALUE_PCTS)
            cam = (item["yaw"], item["pitch"])
            if cam != (0, 0):
                self.assertNotIn(cam, gen_train_set.EVAL_CAMERAS)
            self.assertNotIn(gen_train_set.appearance_key(item["appearance"]), eval_apps)

        # 属性バランス（赤針約50%、inside/outside半々、置き針約35%）
        red_ratio = sum(1 for item in plan if item["appearance"]["needle_color"] == "red") / len(plan)
        inside_ratio = sum(1 for item in plan if item["appearance"]["number_position"] == "inside") / len(plan)
        max_ptr_ratio = sum(1 for item in plan if item["appearance"]["max_pointer"]) / len(plan)
        self.assertAlmostEqual(red_ratio, 0.5, delta=0.05)
        self.assertAlmostEqual(inside_ratio, 0.5, delta=0.05)
        self.assertAlmostEqual(max_ptr_ratio, 0.35, delta=0.03)

    def test_dry_run_with_limit_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            eval_gt = tmp_path / "eval.json"
            eval_gt.write_text(
                json.dumps(
                    [
                        {
                            "appearance": {
                                "sweep_deg": 270,
                                "dial_color": "white",
                                "font": "sans",
                                "needle_shape": "arrow",
                                "needle_color": "black",
                                "number_position": "inside",
                                "bezel_color": "brass",
                            }
                        }
                    ]
                ),
                encoding="utf-8",
            )
            out_dir = tmp_path / "out_dry"
            rc = gen_train_set.main(
                ["--dry-run", "--limit", "5", "--out", str(out_dir), "--eval-gt", str(eval_gt)]
            )
            self.assertEqual(rc, 0)
            self.assertFalse(out_dir.exists())

    def test_build_generate_cjs_args(self):
        batch = [
            {
                "meter_key": "pressure-150",
                "value_percent": 2,
                "yaw": -10,
                "pitch": 10,
                "lighting": "normal",
                "seed": 2000,
                "appearance": {
                    "sweep_deg": 270,
                    "dial_color": "white",
                    "number_position": "inside",
                    "font": "sans",
                    "needle_shape": "lance",
                    "needle_color": "black",
                    "bezel_color": "black",
                    "danger_band": False,
                    "max_pointer": True,
                },
                "round2": {"dial_yellowing": 0.55},
            }
        ]
        cmd = gen_train_set.build_generate_cjs_args(
            batch, Path("C:/tmp/out"), Path("C:/tmp/generate.cjs")
        )
        self.assertEqual(cmd[:2], ["node", str(Path("C:/tmp/generate.cjs"))])
        self.assertIn("--samples", cmd)
        self.assertIn("--dial-yellowing", cmd)
        self.assertIn("--max-pointer", cmd)
        idx_mp = cmd.index("--max-pointer")
        self.assertEqual(cmd[idx_mp + 1], "true")

    def test_collect_gt_and_apply_blur_japanese_path(self):
        blur_id = _find_frame_id_for_blur(True)
        clean_id = _find_frame_id_for_blur(False)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "日本語パス_学習"
            out_dir.mkdir(parents=True, exist_ok=True)

            # 無視されるべきファイル
            (out_dir / "manifest.json").write_text("{}", encoding="utf-8")
            (out_dir / "dummy_blur.json").write_text("{}", encoding="utf-8")

            for idx, (fid, seed) in enumerate([(blur_id, 2000), (clean_id, 2001)]):
                png_path = out_dir / f"{fid}.png"
                _write_dummy_png(png_path, width=160, height=120, pattern="gradient")
                frame_json = {
                    "id": fid,
                    "category": "general",
                    "meter_type": "pressure",
                    "min_value": 0.0,
                    "max_value": 150.0,
                    "true_value": 3.0 + idx,
                    "seed": seed,
                    "condition": {
                        "meter_id": "pressure-150",
                        "value_percent": 2 + idx,
                        "camera_yaw": 0,
                        "camera_pitch": 0,
                        "lighting": "normal",
                        "blur": "none",
                    },
                    "appearance": {
                        "sweep_deg": 240,
                        "dial_color": "cream",
                        "font": "serif",
                        "needle_shape": "lance",
                        "needle_color": "red",
                        "number_position": "outside",
                        "bezel_color": "silver",
                        "danger_band": False,
                        "max_pointer": False,
                    },
                    "degradations": {},
                    "points": _sample_points(80.0, 60.0),
                }
                (out_dir / f"{fid}.json").write_text(
                    json.dumps(frame_json, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            entries = gen_train_set.collect_gt_and_apply_blur(out_dir)
            # 2ベース + 1ブレ = 3件
            self.assertEqual(len(entries), 3)

            gt_path = out_dir / "gt_train.json"
            self.assertTrue(gt_path.is_file())
            raw_bytes = gt_path.read_bytes()
            self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))  # BOM なし

            blur_entries = [e for e in entries if e["condition"]["blur"] != "none"]
            self.assertEqual(len(blur_entries), 1)
            be = blur_entries[0]
            _, expected_w = gen_train_set.should_apply_blur(blur_id)
            self.assertEqual(be["condition"]["blur"], f"motion{expected_w}")
            self.assertIn(expected_w, (9, 13, 19))
            self.assertEqual(be["seed"], 2000)

            blur_png = Path(be["image"])
            self.assertTrue(blur_png.is_file())
            orig_img = gen_train_set.load_image_bgr(out_dir / f"{blur_id}.png")
            blur_img = gen_train_set.load_image_bgr(blur_png)
            self.assertEqual(orig_img.shape, blur_img.shape)
            self.assertFalse(np.array_equal(orig_img, blur_img))

            # 元エントリ側の blur や points が書き換わっていないこと
            orig_entries = [e for e in entries if e["image"].endswith(f"{blur_id}.png")]
            self.assertEqual(len(orig_entries), 1)
            self.assertEqual(orig_entries[0]["condition"]["blur"], "none")
            self.assertEqual(orig_entries[0]["points"], be["points"])

    def test_main_with_mocked_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            eval_gt = tmp_path / "eval.json"
            eval_gt.write_text("[]", encoding="utf-8")
            fake_cjs = tmp_path / "generate.cjs"
            fake_cjs.write_text("// dummy", encoding="utf-8")
            out_dir = tmp_path / "out_mock"

            def fake_run(cmd, check=True):
                meter_idx = cmd.index("--meters") + 1
                meter = cmd[meter_idx]
                vals = cmd[cmd.index("--values") + 1].split(",")
                seeds = cmd[cmd.index("--seed") + 1].split(",")
                for i, (val, seed) in enumerate(zip(vals, seeds)):
                    fid = f"{meter}_v{val}_a{i+1:03d}"
                    _write_dummy_png(out_dir / f"{fid}.png")
                    rec = {
                        "id": fid,
                        "true_value": float(val),
                        "min_value": 0.0,
                        "max_value": 150.0,
                        "seed": int(seed),
                        "condition": {"meter_id": meter, "value_percent": int(val), "camera_yaw": 0, "camera_pitch": 0, "lighting": "normal"},
                        "appearance": {"sweep_deg": 270, "dial_color": "white", "font": "sans", "needle_shape": "lance", "needle_color": "black", "number_position": "inside", "bezel_color": "black"},
                        "degradations": {},
                        "points": _sample_points(80.0, 60.0),
                    }
                    (out_dir / f"{fid}.json").write_text(json.dumps(rec), encoding="utf-8")

            with patch("tools.pose_train.gen_train_set.subprocess.run", side_effect=fake_run) as mocked:
                rc = gen_train_set.main(
                    [
                        "--out", str(out_dir),
                        "--eval-gt", str(eval_gt),
                        "--generate-cjs", str(fake_cjs),
                        "--limit", "2",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(mocked.call_count, 2)
            gt_data = json.loads((out_dir / "gt_train.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(gt_data), 2)
            self.assertEqual({e["seed"] for e in gt_data}, {2000, 2001})


class TestMakeDataset(unittest.TestCase):
    def test_kpt_names_contract(self):
        self.assertEqual(make_dataset.KPT_NAMES, ("center", "zero_pt", "full_pt", "needle_tip"))

    def test_format_yolo_pose_label_in_and_out_of_bounds(self):
        pts = _sample_points(640.0, 480.0)
        line = make_dataset.format_yolo_pose_label(pts, 1280, 960)
        tokens = line.split()
        self.assertEqual(len(tokens), 1 + 4 + 4 * 3)
        self.assertEqual(tokens[0], "0")

        vals = [float(t) for t in tokens[1:]]
        # BBox: rx=200, ry=200, margin=1.4 -> x:[360,920], y:[200,760]
        self.assertAlmostEqual(vals[0], 0.5, places=5)
        self.assertAlmostEqual(vals[1], 0.5, places=5)
        self.assertAlmostEqual(vals[2], (920.0 - 360.0) / 1280.0, places=5)
        self.assertAlmostEqual(vals[3], (760.0 - 200.0) / 960.0, places=5)

        # 全4点が画像内で v=2
        for k in range(4):
            kx, ky, kv = vals[4 + k * 3 : 4 + (k + 1) * 3]
            self.assertGreaterEqual(kx, 0.0)
            self.assertLessEqual(kx, 1.0)
            self.assertGreaterEqual(ky, 0.0)
            self.assertLessEqual(ky, 1.0)
            self.assertEqual(int(kv), 2)

        # needle_tip が画像外に出た場合は (0, 0, 0)
        pts_oob = _sample_points(640.0, 480.0)
        pts_oob["needle_tip"] = [-25.0, 1020.0]
        tokens_oob = make_dataset.format_yolo_pose_label(pts_oob, 1280, 960).split()
        self.assertEqual(tokens_oob[-3:], ["0.000000", "0.000000", "0"])
        # center は依然 v=2
        self.assertEqual(tokens_oob[7], "2")

    def test_build_dataset_splits_val_meter_and_writes_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "変換テスト"
            src_dir = tmp_path / "src"
            src_dir.mkdir(parents=True, exist_ok=True)

            img1 = src_dir / "p150_a001.png"
            img2 = src_dir / "p150_a001_blur.png"
            img_val = src_dir / "p250_a001.png"
            for p in (img1, img2, img_val):
                _write_dummy_png(p, width=200, height=150)

            gt_entries = [
                {
                    "image": str(img1).replace("\\", "/"),
                    "condition": {"meter_id": "pressure-150", "blur": "none"},
                    "points": _sample_points(100.0, 75.0),
                },
                {
                    "image": str(img2).replace("\\", "/"),
                    "condition": {"meter_id": "pressure-150", "blur": "motion9"},
                    "points": _sample_points(100.0, 75.0),
                },
                {
                    "image": str(img_val).replace("\\", "/"),
                    "condition": {"meter_id": "pressure-250", "blur": "none"},
                    "points": _sample_points(100.0, 75.0),
                },
            ]
            gt_path = src_dir / "gt_train.json"
            gt_path.write_text(json.dumps(gt_entries, ensure_ascii=False), encoding="utf-8")

            ds_dir = tmp_path / "yolo_ds"
            counts = make_dataset.build_dataset(gt_path, ds_dir, val_meter="pressure-250")
            self.assertEqual(counts, {"train": 2, "val": 1, "total": 3})

            self.assertTrue((ds_dir / "images" / "train" / "p150_a001.png").is_file())
            self.assertTrue((ds_dir / "images" / "train" / "p150_a001_blur.png").is_file())
            self.assertTrue((ds_dir / "images" / "val" / "p250_a001.png").is_file())
            self.assertTrue((ds_dir / "labels" / "train" / "p150_a001.txt").is_file())
            self.assertTrue((ds_dir / "labels" / "train" / "p150_a001_blur.txt").is_file())
            self.assertTrue((ds_dir / "labels" / "val" / "p250_a001.txt").is_file())

            yaml_text = (ds_dir / "data.yaml").read_text(encoding="utf-8")
            self.assertIn("train: images/train", yaml_text)
            self.assertIn("val: images/val", yaml_text)
            self.assertIn("kpt_shape: [4, 3]", yaml_text)
            self.assertIn("flip_idx: [0, 1, 2, 3]", yaml_text)
            self.assertIn("0: gauge", yaml_text)
            self.assertIn("fliplr: 0.0", yaml_text)


class TestCheckLeakage(unittest.TestCase):
    def _make_entry(
        self,
        *,
        meter_id: str = "pressure-150",
        value_percent: int = 2,
        yaw: int = 0,
        pitch: int = 0,
        lighting: str = "normal",
        dial_color: str = "cream",
        seed: int | None = 2000,
        deg_seed: int | None = None,
        image: str = "C:/nonexistent/a.png",
    ) -> dict:
        degs = {"dial_yellowing": {"strength": 0.5, "seed": deg_seed}} if deg_seed is not None else {}
        entry = {
            "image": image,
            "condition": {
                "meter_id": meter_id,
                "value_percent": value_percent,
                "camera_yaw": yaw,
                "camera_pitch": pitch,
                "lighting": lighting,
            },
            "appearance": {
                "sweep_deg": 270,
                "dial_color": dial_color,
                "font": "sans",
                "needle_shape": "lance",
                "needle_color": "black",
                "number_position": "inside",
                "bezel_color": "black",
            },
            "degradations": degs,
        }
        if seed is not None:
            entry["seed"] = seed
        return entry

    def test_clean_split_passes(self):
        train = [self._make_entry(value_percent=2, dial_color="cream", seed=2000, deg_seed=2000)]
        eval_ = [self._make_entry(value_percent=7, dial_color="white", seed=None, deg_seed=1171)]
        report = check_leakage.check_leakage(train, eval_)
        self.assertFalse(report["has_leakage"])

        with tempfile.TemporaryDirectory() as tmp:
            t_path = Path(tmp) / "train.json"
            e_path = Path(tmp) / "eval.json"
            t_path.write_text(json.dumps(train), encoding="utf-8")
            e_path.write_text(json.dumps(eval_), encoding="utf-8")
            self.assertEqual(check_leakage.main(["--train", str(t_path), "--eval", str(e_path)]), 0)

    def test_detects_value_percent_and_appearance_overlap(self):
        train = [self._make_entry(value_percent=7, dial_color="white", seed=2000)]
        eval_ = [self._make_entry(value_percent=7, dial_color="white", seed=None, deg_seed=1171)]
        report = check_leakage.check_leakage(train, eval_)
        self.assertTrue(report["has_leakage"])
        self.assertEqual(report["overlapping_value_percents"], [7])
        self.assertEqual(len(report["overlapping_appearances"]), 1)

    def test_detects_exact_condition_match(self):
        train = [self._make_entry(value_percent=2, dial_color="cream", seed=2000, deg_seed=2000)]
        eval_ = [self._make_entry(value_percent=2, dial_color="cream", seed=None, deg_seed=1171)]
        report = check_leakage.check_leakage(train, eval_)
        self.assertTrue(report["has_leakage"])
        self.assertEqual(len(report["exact_matches"]), 1)

    def test_detects_seed_overlap_between_top_level_and_degradations(self):
        # 学習側トップレベル seed=2050 vs 評価側 degradations[*].seed=2050
        train = [self._make_entry(value_percent=2, dial_color="cream", seed=2050)]
        eval_ = [self._make_entry(value_percent=7, dial_color="white", seed=None, deg_seed=2050)]
        report = check_leakage.check_leakage(train, eval_)
        self.assertTrue(report["has_leakage"])
        self.assertEqual(report["overlapping_seeds"], [2050])

    def test_detects_out_of_range_train_seed(self):
        train = [self._make_entry(value_percent=2, dial_color="cream", seed=1999)]
        eval_ = [self._make_entry(value_percent=7, dial_color="white", seed=None, deg_seed=1171)]
        report = check_leakage.check_leakage(train, eval_)
        self.assertTrue(report["has_leakage"])
        self.assertEqual(report["out_of_range_train_seeds"], [1999])

        with tempfile.TemporaryDirectory() as tmp:
            t_path = Path(tmp) / "train.json"
            e_path = Path(tmp) / "eval.json"
            t_path.write_text(json.dumps(train), encoding="utf-8")
            e_path.write_text(json.dumps(eval_), encoding="utf-8")
            self.assertEqual(check_leakage.main(["--train", str(t_path), "--eval", str(e_path)]), 1)

    def test_detects_identical_image_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "t.png"
            p2 = Path(tmp) / "e.png"
            _write_dummy_png(p1, pattern="solid")
            _write_dummy_png(p2, pattern="solid")
            self.assertEqual(
                hashlib.sha256(p1.read_bytes()).hexdigest(),
                hashlib.sha256(p2.read_bytes()).hexdigest(),
            )

            train = [self._make_entry(value_percent=2, dial_color="cream", seed=2000, image=str(p1))]
            eval_ = [self._make_entry(value_percent=7, dial_color="white", seed=None, deg_seed=1171, image=str(p2))]
            report = check_leakage.check_leakage(train, eval_)
            self.assertTrue(report["has_leakage"])
            self.assertEqual(len(report["overlapping_image_hashes"]), 1)


if __name__ == "__main__":
    unittest.main()
