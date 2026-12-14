"""統合学習 GT JSON (`gt_train.json`) を YOLO11n-pose データセット形式へ変換するスクリプト。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
from typing import Any

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from pose_detector import KPT_NAMES
except ImportError:
    KPT_NAMES = ('center', 'zero_pt', 'full_pt', 'needle_tip')

BBOX_MARGIN = 1.40
DEFAULT_VAL_METER = "pressure-250"


def load_image_bgr(path: Path) -> np.ndarray:
    """日本語パスに対応して画像を BGR 配列で読み込む。"""
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {path}")
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        raise ValueError(f"Image file is empty: {path}")
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode image: {path}")
    return img


def compute_bbox_xyxy(
    points: dict[str, Any],
    img_w: int,
    img_h: int,
    margin: float = BBOX_MARGIN,
) -> tuple[float, float, float, float]:
    """center と目盛り/針先から余白付き BBox (x1, y1, x2, y2) を計算して画像範囲へ切り詰める。"""
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"Invalid image dimensions: {img_w}x{img_h}")
    if "center" not in points:
        raise ValueError("Missing 'center' in points")

    cx = float(points["center"][0])
    cy = float(points["center"][1])

    ref_pts: list[tuple[float, float]] = []
    for tick in points.get("numbered_ticks", []) or []:
        if isinstance(tick, dict) and "x" in tick and "y" in tick:
            ref_pts.append((float(tick["x"]), float(tick["y"])))
    for k in ("zero_pt", "full_pt", "needle_tip"):
        pt = points.get(k)
        if pt is not None and len(pt) >= 2:
            ref_pts.append((float(pt[0]), float(pt[1])))

    rx = max((abs(px - cx) for px, _ in ref_pts), default=1.0)
    ry = max((abs(py - cy) for _, py in ref_pts), default=1.0)
    rx = max(rx, 1.0)
    ry = max(ry, 1.0)

    x1 = max(0.0, min(float(img_w), cx - margin * rx))
    y1 = max(0.0, min(float(img_h), cy - margin * ry))
    x2 = max(0.0, min(float(img_w), cx + margin * rx))
    y2 = max(0.0, min(float(img_h), cy + margin * ry))
    return (x1, y1, x2, y2)


def format_yolo_pose_label(
    points: dict[str, Any],
    img_w: int,
    img_h: int,
    margin: float = BBOX_MARGIN,
) -> str:
    """1画像分の YOLO-Pose ラベル行を生成する。"""
    x1, y1, x2, y2 = compute_bbox_xyxy(points, img_w, img_h, margin=margin)
    bcx = ((x1 + x2) / 2.0) / float(img_w)
    bcy = ((y1 + y2) / 2.0) / float(img_h)
    bw = max(0.0, x2 - x1) / float(img_w)
    bh = max(0.0, y2 - y1) / float(img_h)

    parts: list[str] = [f"0 {bcx:.6f} {bcy:.6f} {bw:.6f} {bh:.6f}"]
    for kname in KPT_NAMES:
        pt = points.get(kname)
        if pt is None or len(pt) < 2:
            parts.append("0.000000 0.000000 0")
            continue
        kx, ky = float(pt[0]), float(pt[1])
        if 0.0 <= kx <= float(img_w) and 0.0 <= ky <= float(img_h):
            parts.append(f"{kx / float(img_w):.6f} {ky / float(img_h):.6f} 2")
        else:
            parts.append("0.000000 0.000000 0")

    return " ".join(parts)


def write_data_yaml(out_dir: Path) -> Path:
    """YOLO11n-pose 用の data.yaml を書き出す。"""
    yaml_path = out_dir / "data.yaml"
    root_posix = str(out_dir.resolve()).replace("\\", "/")
    content = (
        "# NOTE: Train with fliplr: 0.0 (fliplr=0.0) — horizontal flip reverses\n"
        "# clockwise/counter-clockwise scale direction and breaks zero_pt/full_pt semantics.\n"
        f"path: {json.dumps(root_posix, ensure_ascii=False)}\n"
        "train: images/train\n"
        "val: images/val\n"
        f"kpt_shape: [{len(KPT_NAMES)}, 3]\n"
        f"flip_idx: {list(range(len(KPT_NAMES)))}\n"
        "names:\n"
        "  0: gauge\n"
    )
    with yaml_path.open("w", encoding="utf-8") as f:
        f.write(content)
    return yaml_path


def build_dataset(
    gt_path: Path,
    out_dir: Path,
    val_meter: str = DEFAULT_VAL_METER,
) -> dict[str, int]:
    """統合 GT JSON から YOLO-Pose 形式のデータセットを構築する。"""
    if not gt_path.is_file():
        raise FileNotFoundError(f"Ground truth JSON not found: {gt_path}")

    with gt_path.open("r", encoding="utf-8") as f:
        entries = json.load(f)
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Ground truth JSON must be a non-empty list: {gt_path}")

    for split in ("train", "val"):
        (out_dir / "images" / split).mkdir(parents=True, exist_ok=True)
        (out_dir / "labels" / split).mkdir(parents=True, exist_ok=True)

    counts = {"train": 0, "val": 0}
    seen_stems: dict[str, set[str]] = {"train": set(), "val": set()}

    for entry in entries:
        cond = entry.get("condition") or {}
        meter_id = cond.get("meter_id")
        split = "val" if meter_id == val_meter else "train"

        src_img = Path(entry["image"])
        img = load_image_bgr(src_img)
        img_h, img_w = img.shape[:2]

        stem = src_img.stem
        if stem in seen_stems[split]:
            raise ValueError(f"Duplicate image stem '{stem}' in split '{split}'")
        seen_stems[split].add(stem)

        dst_img = out_dir / "images" / split / src_img.name
        shutil.copy2(src_img, dst_img)

        label_line = format_yolo_pose_label(entry["points"], img_w, img_h)
        dst_label = out_dir / "labels" / split / f"{stem}.txt"
        with dst_label.open("w", encoding="utf-8") as f:
            f.write(label_line + "\n")

        counts[split] += 1

    write_data_yaml(out_dir)
    counts["total"] = counts["train"] + counts["val"]
    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert gt_train.json to YOLO11n-pose dataset format."
    )
    parser.add_argument("--gt", type=Path, required=True, help="Path to gt_train.json")
    parser.add_argument("--out", type=Path, required=True, help="Output YOLO dataset directory")
    parser.add_argument("--val-meter", type=str, default=DEFAULT_VAL_METER, help="Meter ID reserved for validation split")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    counts = build_dataset(args.gt, args.out, val_meter=args.val_meter)
    print(
        f"Dataset created at {args.out}: train={counts['train']}, "
        f"val={counts['val']} (val_meter={args.val_meter}), total={counts['total']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
