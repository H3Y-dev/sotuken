"""3D 合成学習データ生成スクリプト（L2 案: 既存10計器、評価セットと非重複分割）。"""

from __future__ import annotations

import argparse
from collections import defaultdict
import copy
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from typing import Any

import cv2
import numpy as np

DEFAULT_OUT_DIR = Path(r"C:\卒研\合成画像\pose_train_20261214")
DEFAULT_EVAL_GT = Path(r"C:\卒研\合成画像\テスト用QR付き_20261030\正解_QR付き.json")
DEFAULT_GENERATE_CJS = Path(r"C:\卒研\meter3d-demo\batch\generate.cjs")

RNG_SEED = 20261214
SEED_MIN = 2000
SEED_MAX = 9999

METER_RANGES: dict[str, tuple[float, float]] = {
    "pressure-150": (0.0, 150.0),
    "pressure-400": (0.0, 400.0),
    "temperature-100": (0.0, 100.0),
    "pressure-1.0": (0.0, 1.0),
    "pressure-1.6": (0.0, 1.6),
    "pressure-250": (0.0, 250.0),
    "pressure-16": (0.0, 16.0),
    "pressure--0.1:0.5": (-0.1, 0.5),
    "temperature-60": (0.0, 60.0),
    "temperature--20:120": (-20.0, 120.0),
}
METER_KEYS = tuple(METER_RANGES.keys())

TRAIN_VALUE_PCTS = (2, 5, 10, 18, 21, 31, 39, 45, 50, 57, 62, 68, 75, 81, 88, 97)
EVAL_VALUE_PCTS = frozenset({7, 14, 23, 27, 36, 42, 48, 53, 59, 64, 71, 78, 84, 93})

FRONTAL_CAMERAS = ((0, 0), (-5, 0), (5, 0), (0, -5), (0, 5))
EVAL_CAMERAS = frozenset({(0, 0), (15, 0), (30, 0), (45, 0), (60, 0), (0, 25)})
OBLIQUE_CAMERAS = tuple(
    (yaw, pitch)
    for yaw in (-28, -22, -17, -10, 10, 17, 22, 28)
    for pitch in (-18, -10, 0, 10, 18)
    if (yaw, pitch) not in EVAL_CAMERAS
)

DEGRADATION_KEYS_7 = (
    "dial_yellowing",
    "dial_dirt",
    "faded_print",
    "glass_scratches",
    "glass_fog",
    "glass_droplets",
    "uneven_lighting",
)
EXTRA_QUALITY_KEYS = (
    "cluttered_background",
    "sensor_noise",
    "color_cast",
    "bezel_shadow",
    "jpeg_compression",
)
DEGRADATION_STRENGTHS = (0.35, 0.55, 0.8)
BLUR_WIDTHS = (9, 13, 19)

APPEARANCE_SPACE = {
    "sweep_deg": (270, 240, 300),
    "dial_color": ("white", "black", "cream"),
    "font": ("sans", "serif", "mono"),
    "needle_shape": ("lance", "arrow", "counterweight"),
    "needle_color": ("black", "red"),
    "number_position": ("inside", "outside"),
    "bezel_color": ("black", "silver", "brass"),
}

IGNORED_JSON_NAMES = {
    "manifest.json",
    "gt_train.json",
    "groundtruth_synthetic.json",
    "report.json",
    "summary.json",
}

# 基本900枚（10計器×90枚）の区分別配分
CATEGORY_COUNTS = (
    ("正面・きれい", 360),
    ("軽い斜め", 270),
    ("汚れ", 135),
    ("背景と画質", 45),
    ("グレア", 90),
)


def appearance_key(app: dict[str, Any]) -> tuple[int, str, str, str, str, str, str]:
    """外観7属性の比較用タプルを返す。"""
    return (
        int(app["sweep_deg"]),
        str(app["dial_color"]),
        str(app["font"]),
        str(app["needle_shape"]),
        str(app["needle_color"]),
        str(app["number_position"]),
        str(app["bezel_color"]),
    )


def load_eval_appearances(eval_gt_path: Path | None) -> set[tuple[int, str, str, str, str, str, str]]:
    """評価側 GT から外観7属性の組を読み込む。"""
    if eval_gt_path is None:
        return set()
    if not eval_gt_path.is_file():
        raise FileNotFoundError(f"Evaluation ground truth not found: {eval_gt_path}")
    with eval_gt_path.open("r", encoding="utf-8") as f:
        entries = json.load(f)
    return {
        appearance_key(e["appearance"])
        for e in entries
        if isinstance(e, dict) and isinstance(e.get("appearance"), dict)
    }


def build_complement_appearances(
    eval_appearances: set[tuple[int, str, str, str, str, str, str]],
) -> list[tuple[int, str, str, str, str, str, str]]:
    """全972通りのうち評価セットに出てこない補集合を返す。"""
    all_combos = itertools.product(
        APPEARANCE_SPACE["sweep_deg"],
        APPEARANCE_SPACE["dial_color"],
        APPEARANCE_SPACE["font"],
        APPEARANCE_SPACE["needle_shape"],
        APPEARANCE_SPACE["needle_color"],
        APPEARANCE_SPACE["number_position"],
        APPEARANCE_SPACE["bezel_color"],
    )
    complement = [c for c in all_combos if c not in eval_appearances]
    if not complement:
        raise ValueError("Complement appearance pool is empty.")
    return complement


def _make_balanced_appearance_stream(
    complement: list[tuple[int, str, str, str, str, str, str]],
    count: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """赤針約50%・number_position 半々・max_pointer 約35% で外観リストを作る。"""
    buckets: dict[tuple[str, str], list[tuple[int, str, str, str, str, str, str]]] = {
        ("black", "inside"): [],
        ("black", "outside"): [],
        ("red", "inside"): [],
        ("red", "outside"): [],
    }
    for tup in complement:
        key = (tup[4], tup[5])
        buckets[key].append(tup)
    for lst in buckets.values():
        rng.shuffle(lst)

    non_empty_keys = [k for k, v in buckets.items() if v]
    bucket_idx = {k: 0 for k in non_empty_keys}

    n_max_pointer = round(count * 0.35)
    max_flags = [True] * n_max_pointer + [False] * (count - n_max_pointer)
    rng.shuffle(max_flags)

    n_danger = count // 2
    danger_flags = [True] * n_danger + [False] * (count - n_danger)
    rng.shuffle(danger_flags)

    out: list[dict[str, Any]] = []
    for i in range(count):
        bkey = non_empty_keys[i % len(non_empty_keys)]
        pool = buckets[bkey]
        tup = pool[bucket_idx[bkey] % len(pool)]
        bucket_idx[bkey] += 1
        out.append(
            {
                "sweep_deg": tup[0],
                "dial_color": tup[1],
                "font": tup[2],
                "needle_shape": tup[3],
                "needle_color": tup[4],
                "number_position": tup[5],
                "bezel_color": tup[6],
                "danger_band": danger_flags[i],
                "max_pointer": max_flags[i],
            }
        )
    return out


def build_generation_plan(
    eval_appearances: set[tuple[int, str, str, str, str, str, str]],
    limit: int | None = None,
    seed_start: int = SEED_MIN,
    rng_seed: int = RNG_SEED,
) -> list[dict[str, Any]]:
    """900枚の基本生成計画を組み立てる（limit 指定時は先頭から切り出す）。"""
    if limit is not None and limit < 1:
        raise ValueError(f"--limit must be positive, got {limit}")

    rng = random.Random(rng_seed)
    complement = build_complement_appearances(eval_appearances)

    total_base = sum(c for _, c in CATEGORY_COUNTS)  # 900
    assert total_base == 900

    # 各計器に90枚ずつ均等に割り当てる（正面36, 斜め27, 汚れ13-14, 背景4-5, グレア9）
    per_meter_cats: list[str] = []
    # 計器内の順序を定義し、後で計器をラウンドロビンに並べる
    meter_plans: dict[str, list[dict[str, Any]]] = {m: [] for m in METER_KEYS}

    # 計器ごとのカテゴリ割り当て（全計器90枚、合算で 360/270/135/45/90）
    per_meter_counts = []
    for idx, m in enumerate(METER_KEYS):
        # 135 と 45 を 10計器へ 14/13, 4/5 で配分し、各計器合計が90になるようにする
        n_dirt = 14 if idx < 5 else 13
        n_bg = 4 if idx < 5 else 5
        per_meter_counts.append((m, 36, 27, n_dirt, n_bg, 9))

    # 全900枚分の外観ストリーム
    appearances = _make_balanced_appearance_stream(complement, total_base, rng)
    app_cursor = 0

    dirt_idx = 0
    bg_idx = 0
    val_idx = 0
    cam_oblique_idx = 0
    cam_frontal_idx = 0

    for m, n_front, n_obl, n_dirt, n_bg, n_glare in per_meter_counts:
        # 1. 正面・きれい
        for _ in range(n_front):
            yaw, pitch = FRONTAL_CAMERAS[cam_frontal_idx % len(FRONTAL_CAMERAS)]
            cam_frontal_idx += 1
            pct = TRAIN_VALUE_PCTS[val_idx % len(TRAIN_VALUE_PCTS)]
            val_idx += 1
            meter_plans[m].append(
                {
                    "meter_key": m,
                    "value_percent": pct,
                    "yaw": yaw,
                    "pitch": pitch,
                    "lighting": "normal",
                    "appearance": appearances[app_cursor],
                    "round2": {},
                    "category": "正面・きれい",
                }
            )
            app_cursor += 1

        # 2. 軽い斜め
        for _ in range(n_obl):
            yaw, pitch = OBLIQUE_CAMERAS[cam_oblique_idx % len(OBLIQUE_CAMERAS)]
            cam_oblique_idx += 1
            pct = TRAIN_VALUE_PCTS[val_idx % len(TRAIN_VALUE_PCTS)]
            val_idx += 1
            meter_plans[m].append(
                {
                    "meter_key": m,
                    "value_percent": pct,
                    "yaw": yaw,
                    "pitch": pitch,
                    "lighting": "normal",
                    "appearance": appearances[app_cursor],
                    "round2": {},
                    "category": "軽い斜め",
                }
            )
            app_cursor += 1

        # 3. 汚れ（7種ほぼ均等、正面または軽い斜め）
        for i_d in range(n_dirt):
            if i_d % 2 == 0:
                yaw, pitch = FRONTAL_CAMERAS[cam_frontal_idx % len(FRONTAL_CAMERAS)]
                cam_frontal_idx += 1
            else:
                yaw, pitch = OBLIQUE_CAMERAS[cam_oblique_idx % len(OBLIQUE_CAMERAS)]
                cam_oblique_idx += 1
            pct = TRAIN_VALUE_PCTS[val_idx % len(TRAIN_VALUE_PCTS)]
            val_idx += 1
            deg_key = DEGRADATION_KEYS_7[dirt_idx % len(DEGRADATION_KEYS_7)]
            strength = DEGRADATION_STRENGTHS[(dirt_idx // len(DEGRADATION_KEYS_7)) % len(DEGRADATION_STRENGTHS)]
            dirt_idx += 1
            meter_plans[m].append(
                {
                    "meter_key": m,
                    "value_percent": pct,
                    "yaw": yaw,
                    "pitch": pitch,
                    "lighting": "normal",
                    "appearance": appearances[app_cursor],
                    "round2": {deg_key: strength},
                    "category": "汚れ",
                }
            )
            app_cursor += 1

        # 4. 背景と画質
        for i_b in range(n_bg):
            if i_b % 2 == 0:
                yaw, pitch = FRONTAL_CAMERAS[cam_frontal_idx % len(FRONTAL_CAMERAS)]
                cam_frontal_idx += 1
            else:
                yaw, pitch = OBLIQUE_CAMERAS[cam_oblique_idx % len(OBLIQUE_CAMERAS)]
                cam_oblique_idx += 1
            pct = TRAIN_VALUE_PCTS[val_idx % len(TRAIN_VALUE_PCTS)]
            val_idx += 1
            bg_key = EXTRA_QUALITY_KEYS[bg_idx % len(EXTRA_QUALITY_KEYS)]
            strength = DEGRADATION_STRENGTHS[(bg_idx // len(EXTRA_QUALITY_KEYS)) % len(DEGRADATION_STRENGTHS)]
            bg_idx += 1
            meter_plans[m].append(
                {
                    "meter_key": m,
                    "value_percent": pct,
                    "yaw": yaw,
                    "pitch": pitch,
                    "lighting": "normal",
                    "appearance": appearances[app_cursor],
                    "round2": {bg_key: strength},
                    "category": "背景と画質",
                }
            )
            app_cursor += 1

        # 5. グレア
        for i_g in range(n_glare):
            if i_g % 2 == 0:
                yaw, pitch = FRONTAL_CAMERAS[cam_frontal_idx % len(FRONTAL_CAMERAS)]
                cam_frontal_idx += 1
            else:
                yaw, pitch = OBLIQUE_CAMERAS[cam_oblique_idx % len(OBLIQUE_CAMERAS)]
                cam_oblique_idx += 1
            pct = TRAIN_VALUE_PCTS[val_idx % len(TRAIN_VALUE_PCTS)]
            val_idx += 1
            meter_plans[m].append(
                {
                    "meter_key": m,
                    "value_percent": pct,
                    "yaw": yaw,
                    "pitch": pitch,
                    "lighting": "glare",
                    "appearance": appearances[app_cursor],
                    "round2": {},
                    "category": "グレア",
                }
            )
            app_cursor += 1

    # 計器ごとにシャッフルした上でラウンドロビンに並べ、--limit の少枚数でも全計器・全区分が含まれるようにする
    for m in METER_KEYS:
        rng.shuffle(meter_plans[m])

    interleaved: list[dict[str, Any]] = []
    max_len = max(len(v) for v in meter_plans.values())
    for i in range(max_len):
        for m in METER_KEYS:
            if i < len(meter_plans[m]):
                interleaved.append(meter_plans[m][i])

    if limit is not None:
        interleaved = interleaved[:limit]

    if seed_start < SEED_MIN or seed_start + len(interleaved) - 1 > SEED_MAX:
        raise ValueError(
            f"Assigned seeds would exceed allowed range {SEED_MIN}..{SEED_MAX}: "
            f"{seed_start}..{seed_start + len(interleaved) - 1}"
        )

    for idx, item in enumerate(interleaved):
        item["seed"] = seed_start + idx

    return interleaved


def build_generate_cjs_args(
    batch: list[dict[str, Any]],
    out_dir: Path,
    generate_cjs: Path,
    chrome_path: str | None = None,
) -> list[str]:
    """同一計器バッチに対する `node generate.cjs` コマンド引数リストを構築する。"""
    if not batch:
        raise ValueError("Batch must not be empty.")
    meter_keys = {item["meter_key"] for item in batch}
    if len(meter_keys) != 1:
        raise ValueError(f"Batch must contain a single meter_key, got {meter_keys}")
    meter_key = next(iter(meter_keys))

    cmd = [
        "node",
        str(generate_cjs),
        "--out",
        str(out_dir),
        "--samples",
        str(len(batch)),
        "--meters",
        meter_key,
        "--values",
        ",".join(str(item["value_percent"]) for item in batch),
        "--cameras",
        ",".join(f"{item['yaw']}:{item['pitch']}" for item in batch),
        "--lightings",
        ",".join(item["lighting"] for item in batch),
        "--seed",
        ",".join(str(item["seed"]) for item in batch),
    ]

    app_flag_map = {
        "sweep_deg": "--sweep-deg",
        "dial_color": "--dial-color",
        "number_position": "--number-position",
        "font": "--font",
        "needle_shape": "--needle-shape",
        "needle_color": "--needle-color",
        "bezel_color": "--bezel-color",
        "danger_band": "--danger-band",
        "max_pointer": "--max-pointer",
    }
    for key, flag in app_flag_map.items():
        vals = []
        for item in batch:
            v = item["appearance"][key]
            if isinstance(v, bool):
                vals.append("true" if v else "false")
            else:
                vals.append(str(v))
        cmd.extend([flag, ",".join(vals)])

    active_r2_keys = sorted({k for item in batch for k in item.get("round2", {}).keys()})
    for r2_key in active_r2_keys:
        flag = "--" + r2_key.replace("_", "-")
        vals = [str(item.get("round2", {}).get(r2_key, 0)) for item in batch]
        cmd.extend([flag, ",".join(vals)])

    if chrome_path:
        cmd.extend(["--chrome", chrome_path])

    return cmd


def load_image_bgr(path: Path) -> np.ndarray:
    """日本語パス対応で画像を BGR 配列として読み込む。"""
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {path}")
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        raise ValueError(f"Image file is empty: {path}")
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode image: {path}")
    return img


def save_image_png(path: Path, img: np.ndarray) -> None:
    """日本語パス対応で画像を PNG として保存する。"""
    ok, encoded = cv2.imencode(".png", img)
    if not ok or encoded is None:
        raise RuntimeError(f"Failed to encode PNG: {path}")
    encoded.tofile(str(path))


def should_apply_blur(frame_id: str) -> tuple[bool, int | None]:
    """フレーム ID の SHA-256 ハッシュに基づき横ブレ対象 (10%) と幅 {9, 13, 19} を決める。"""
    digest = hashlib.sha256(frame_id.encode("utf-8")).hexdigest()
    h = int(digest[:8], 16)
    if h % 10 != 0:
        return False, None
    width = BLUR_WIDTHS[(h // 10) % len(BLUR_WIDTHS)]
    return True, width


def apply_horizontal_motion_blur(img: np.ndarray, width: int) -> np.ndarray:
    """幅 width の正規化水平モーションブラーを適用する。"""
    if width <= 0:
        raise ValueError(f"Blur width must be positive, got {width}")
    kernel = np.ones((1, width), dtype=np.float32) / float(width)
    return cv2.filter2D(img, -1, kernel)


def _discover_frame_jsons(out_dir: Path) -> list[Path]:
    """out_dir 配下の個別フレーム <id>.json を列挙する（manifest / *_blur.json 等を除外）。"""
    found: list[Path] = []
    for p in sorted(out_dir.glob("*.json")):
        name = p.name
        if name in IGNORED_JSON_NAMES or name.endswith("_blur.json"):
            continue
        if name.startswith(("report", "summary", "smoke", "eval")):
            continue
        found.append(p)
    return found


def build_gt_entry(frame_json_path: Path, data: dict[str, Any], png_path: Path) -> dict[str, Any]:
    """個別フレーム JSON から統合 GT の1エントリを組み立てる。"""
    cond = copy.deepcopy(data.get("condition", {}))
    cond.setdefault("blur", "none")
    meter_id = cond.get("meter_id")

    min_val = data.get("min_value")
    if min_val is None:
        if meter_id in METER_RANGES:
            min_val = METER_RANGES[meter_id][0]
        else:
            min_val = 0.0
    max_val = data.get("max_value")
    if max_val is None and meter_id in METER_RANGES:
        max_val = METER_RANGES[meter_id][1]

    if "seed" not in data or data["seed"] is None:
        raise ValueError(f"Missing top-level 'seed' in {frame_json_path}")

    return {
        "image": str(png_path.resolve()).replace("\\", "/"),
        "true_value": float(data["true_value"]),
        "min_value": float(min_val),
        "max_value": float(max_val),
        "scope": "synthetic",
        "category": data.get("category") or cond.get("category") or "general",
        "condition": cond,
        "appearance": copy.deepcopy(data.get("appearance", {})),
        "degradations": copy.deepcopy(data.get("degradations", {})),
        "points": copy.deepcopy(data.get("points", {})),
        "seed": int(data["seed"]),
    }


def collect_gt_and_apply_blur(
    out_dir: Path,
    category_by_seed: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """生成済み `<id>.json` を統合し、10% の画像へ横ブレを掛けて `gt_train.json` を書き出す。"""
    frame_jsons = _discover_frame_jsons(out_dir)
    if not frame_jsons:
        raise FileNotFoundError(f"No frame JSON files found in {out_dir}")

    entries: list[dict[str, Any]] = []
    for json_path in frame_jsons:
        png_path = json_path.with_suffix(".png")
        if not png_path.is_file():
            raise FileNotFoundError(f"Missing companion PNG for {json_path}: {png_path}")

        with json_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        entry = build_gt_entry(json_path, data, png_path)
        if category_by_seed and entry["seed"] in category_by_seed:
            entry["category"] = category_by_seed[entry["seed"]]
        entries.append(entry)

        frame_id = str(data.get("id") or json_path.stem)
        do_blur, width = should_apply_blur(frame_id)
        if do_blur and width is not None:
            img = load_image_bgr(png_path)
            blurred = apply_horizontal_motion_blur(img, width)
            blur_png_path = out_dir / f"{json_path.stem}_blur.png"
            save_image_png(blur_png_path, blurred)

            blur_entry = copy.deepcopy(entry)
            blur_entry["image"] = str(blur_png_path.resolve()).replace("\\", "/")
            blur_entry["condition"]["blur"] = f"motion{width}"
            entries.append(blur_entry)

    gt_path = out_dir / "gt_train.json"
    with gt_path.open("w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)

    return entries


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate 3D synthetic training dataset (L2) and build gt_train.json."
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output directory")
    parser.add_argument("--eval-gt", type=Path, default=DEFAULT_EVAL_GT, help="Evaluation GT JSON for complement check")
    parser.add_argument("--generate-cjs", type=Path, default=DEFAULT_GENERATE_CJS, help="Path to meter3d-demo batch/generate.cjs")
    parser.add_argument("--chrome", type=str, default=None, help="Optional Chrome executable path")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of base frames (smoke test)")
    parser.add_argument("--dry-run", action="store_true", help="Print generation plan summary without rendering or writing")
    parser.add_argument("--skip-render", action="store_true", help="Skip Node/Chrome rendering and build gt_train.json from existing files")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    eval_appearances = load_eval_appearances(args.eval_gt)
    plan = build_generation_plan(eval_appearances, limit=args.limit)

    by_meter: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_cat: dict[str, int] = defaultdict(int)
    for item in plan:
        by_meter[item["meter_key"]].append(item)
        by_cat[item["category"]] += 1

    print(
        f"Plan ready: {len(plan)} base frames, {len(by_meter)} meters, "
        f"seeds {plan[0]['seed']}..{plan[-1]['seed']}"
    )
    print(f"Categories: {dict(sorted(by_cat.items()))}")

    if args.dry_run:
        sample = plan[:3]
        print("Dry-run sample frames:")
        print(json.dumps(sample, indent=2, ensure_ascii=False))
        return 0

    args.out.mkdir(parents=True, exist_ok=True)

    if not args.skip_render:
        if not args.generate_cjs.is_file():
            raise FileNotFoundError(f"generate.cjs not found: {args.generate_cjs}")
        for meter_key in METER_KEYS:
            batch = by_meter.get(meter_key)
            if not batch:
                continue
            # 1バッチ90枚以下なら単一呼び出しでコマンド長制限内に収まる
            if len(batch) > 90:
                raise ValueError(f"Unexpected batch size > 90 for {meter_key}: {len(batch)}")
            cmd = build_generate_cjs_args(batch, args.out, args.generate_cjs, chrome_path=args.chrome)
            print(f"Rendering {meter_key}: {len(batch)} frames...")
            subprocess.run(cmd, check=True)

    category_by_seed = {item["seed"]: item["category"] for item in plan}
    entries = collect_gt_and_apply_blur(args.out, category_by_seed=category_by_seed)
    n_blur = sum(1 for e in entries if e["condition"].get("blur", "none") != "none")
    print(f"Wrote {len(entries)} entries ({len(entries) - n_blur} base + {n_blur} blur) to {args.out / 'gt_train.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
