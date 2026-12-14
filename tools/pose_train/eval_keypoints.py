"""3D評価セットの正解 points と pose_detector の予測を比較・集計する評価CLI。"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pose_detector

DEFAULT_GT_PATH = Path(r"C:\卒研\合成画像\テスト用QR付き_20261030\正解_QR付き.json")
DEFAULT_MODEL_PATH = REPO_ROOT / "models" / "gauge_pose.onnx"
TOLERANCE_FS = 2.5


def read_image_bgr(image_path: Path) -> np.ndarray | None:
    """日本語パスに対応して画像を BGR で読み込む。"""
    if not image_path.is_file():
        return None
    buf = np.fromfile(str(image_path), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def load_gt_entries(gt_path: Path) -> list[dict[str, Any]]:
    """正解JSONを読み込む。"""
    with gt_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return list(data.get("entries") or data.get("images") or [])
    return []


def compute_dial_radius(points: dict[str, Any]) -> float | None:
    """GT の center から zero_pt / full_pt / numbered_ticks までの距離中央値（px）を返す。"""
    center = points.get("center")
    if not center or len(center) < 2:
        return None
    cx, cy = float(center[0]), float(center[1])
    dists: list[float] = []
    for key in ("zero_pt", "full_pt"):
        pt = points.get(key)
        if pt and len(pt) >= 2:
            d = math.hypot(float(pt[0]) - cx, float(pt[1]) - cy)
            if d > 1e-6:
                dists.append(d)
    for tick in points.get("numbered_ticks") or ():
        if isinstance(tick, dict) and "x" in tick and "y" in tick:
            d = math.hypot(float(tick["x"]) - cx, float(tick["y"]) - cy)
            if d > 1e-6:
                dists.append(d)
    if not dists:
        return None
    return float(np.median(dists))


def resolve_image_path(entry: dict[str, Any], gt_dir: Path | None) -> Path:
    raw = Path(str(entry.get("image") or ""))
    if raw.is_absolute() or gt_dir is None:
        return raw
    return (gt_dir / raw).resolve()


def evaluate_entry(
    entry: dict[str, Any],
    model_path: str | Path,
    *,
    gt_dir: Path | None = None,
) -> dict[str, Any]:
    """1件分のキーポイント誤差・針先角度誤差・pose_value 誤差を計算する。"""
    img_path = resolve_image_path(entry, gt_dir)
    cond = entry.get("condition") or {}
    category = str(entry.get("category") or cond.get("category") or "unknown")
    yaw = cond.get("camera_yaw")

    row: dict[str, Any] = {
        "image": str(img_path),
        "category": category,
        "camera_yaw": yaw,
        "status": "no_gt_points",
        "dial_radius": None,
        "kpt_errors_px": {},
        "kpt_errors_norm": {},
        "kpt_confs": {},
        "angle_err_deg": None,
        "pose_value": None,
        "true_value": entry.get("true_value"),
        "err_fs": None,
        "within_2_5_fs": False,
    }

    points = entry.get("points")
    if not isinstance(points, dict) or not all(k in points for k in pose_detector.KPT_NAMES):
        return row

    img = read_image_bgr(img_path)
    if img is None:
        row["status"] = "image_missing"
        return row

    dial_radius = compute_dial_radius(points)
    row["dial_radius"] = dial_radius

    res, status = pose_detector.detect(img, model_path)
    row["status"] = status
    if res is None or status != "ok":
        return row

    for name in pose_detector.KPT_NAMES:
        gx, gy = float(points[name][0]), float(points[name][1])
        px, py, conf = res.keypoints[name]
        err_px = math.hypot(px - gx, py - gy)
        row["kpt_errors_px"][name] = err_px
        row["kpt_confs"][name] = conf
        if dial_radius is not None and dial_radius > 0:
            row["kpt_errors_norm"][name] = err_px / dial_radius

    gt_cx, gt_cy = float(points["center"][0]), float(points["center"][1])
    gt_tx, gt_ty = float(points["needle_tip"][0]), float(points["needle_tip"][1])
    pred_tx, pred_ty, _ = res.keypoints["needle_tip"]
    if (
        math.hypot(gt_tx - gt_cx, gt_ty - gt_cy) > 1e-6
        and math.hypot(pred_tx - gt_cx, pred_ty - gt_cy) > 1e-6
    ):
        gt_ang = math.atan2(gt_ty - gt_cy, gt_tx - gt_cx)
        pred_ang = math.atan2(pred_ty - gt_cy, pred_tx - gt_cx)
        diff = abs((pred_ang - gt_ang + math.pi) % (2.0 * math.pi) - math.pi)
        row["angle_err_deg"] = math.degrees(diff)

    min_val = entry.get("min_value")
    max_val = entry.get("max_value")
    true_val = entry.get("true_value")
    if min_val is not None and max_val is not None:
        val = pose_detector.pose_value(res, float(min_val), float(max_val), cw=True)
        row["pose_value"] = val
        span = abs(float(max_val) - float(min_val))
        if val is not None and true_val is not None and span > 0:
            err_fs = abs(val - float(true_val)) / span * 100.0
            row["err_fs"] = err_fs
            row["within_2_5_fs"] = err_fs <= TOLERANCE_FS

    return row


def _stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean": None, "median": None, "p95": None}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "mean": float(np.mean(arr)),
        "median": float(np.median(arr)),
        "p95": float(np.percentile(arr, 95)),
    }


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    detected = sum(1 for r in rows if r["status"] == "ok")
    pose_valid = sum(1 for r in rows if r["pose_value"] is not None)
    passed = sum(1 for r in rows if r["within_2_5_fs"])

    kpt_px = {
        name: _stats([r["kpt_errors_px"][name] for r in rows if name in r["kpt_errors_px"]])
        for name in pose_detector.KPT_NAMES
    }
    kpt_norm = {
        name: _stats([r["kpt_errors_norm"][name] for r in rows if name in r["kpt_errors_norm"]])
        for name in pose_detector.KPT_NAMES
    }
    angle_err = _stats([r["angle_err_deg"] for r in rows if r["angle_err_deg"] is not None])

    return {
        "total": total,
        "detected": detected,
        "pose_value_valid": pose_valid,
        "within_2_5_fs_count": passed,
        "within_2_5_fs_rate": (passed / total * 100.0) if total > 0 else 0.0,
        "angle_err_deg": angle_err,
        "kpt_px": kpt_px,
        "kpt_norm": kpt_norm,
    }


def summarize_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """カテゴリ別・斜め(yaw<=30)・全体の集計を返す。"""
    by_category: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_category.setdefault(r["category"], []).append(r)

    summary: dict[str, Any] = {
        "overall": _summarize_group(rows),
        "categories": {cat: _summarize_group(cat_rows) for cat, cat_rows in sorted(by_category.items())},
    }
    oblique_30 = [
        r for r in rows
        if r["category"] == "斜め" and r.get("camera_yaw") is not None and abs(float(r["camera_yaw"])) <= 30.0
    ]
    if oblique_30:
        summary["subsets"] = {"斜め(yaw<=30)": _summarize_group(oblique_30)}
    else:
        summary["subsets"] = {}
    return summary


def evaluate_dataset(
    entries: list[dict[str, Any]],
    model_path: str | Path,
    *,
    gt_dir: Path | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """エントリー一覧を評価し、結果行と集計を返す。"""
    target = [
        e for e in entries
        if category is None or (e.get("category") or (e.get("condition") or {}).get("category")) == category
    ]
    rows = [evaluate_entry(entry, model_path, gt_dir=gt_dir) for entry in target]
    return {
        "model": str(model_path),
        "summary": summarize_results(rows),
        "results": rows,
    }


def _fmt(val: float | None, fmt: str = ".2f") -> str:
    return "-" if val is None else format(val, fmt)


def print_summary(summary: dict[str, Any]) -> None:
    """集計結果を見やすい表形式で標準出力へ出す。"""
    groups: list[tuple[str, dict[str, Any]]] = []
    for cat, stats in summary.get("categories", {}).items():
        groups.append((cat, stats))
    for sub_name, stats in summary.get("subsets", {}).items():
        groups.append((sub_name, stats))
    groups.append(("ALL", summary["overall"]))

    print("=== Pose Keypoint Evaluation Summary ===")
    header = (
        f"{'Group':<16} {'N':>4} {'Det':>4} {'Val':>4} "
        f"{'<=2.5%FS':>12} {'AngMed':>7} {'AngP95':>7} "
        f"{'TipPxMed':>8} {'TipRMed':>8}"
    )
    print(header)
    print("-" * len(header))
    for name, st in groups:
        ang = st["angle_err_deg"]
        tip_px = st["kpt_px"]["needle_tip"]
        tip_norm = st["kpt_norm"]["needle_tip"]
        pass_str = f"{st['within_2_5_fs_count']}/{st['total']} ({st['within_2_5_fs_rate']:.1f}%)"
        print(
            f"{name:<16} {st['total']:>4} {st['detected']:>4} {st['pose_value_valid']:>4} "
            f"{pass_str:>12} {_fmt(ang['median']):>7} {_fmt(ang['p95']):>7} "
            f"{_fmt(tip_px['median']):>8} {_fmt(tip_norm['median'], '.4f'):>8}"
        )

    print("\n--- Per-Keypoint Median Error (px / R) ---")
    for name, st in groups:
        parts = []
        for kpt in pose_detector.KPT_NAMES:
            px_med = _fmt(st["kpt_px"][kpt]["median"])
            norm_med = _fmt(st["kpt_norm"][kpt]["median"], ".4f")
            parts.append(f"{kpt}={px_med}px/{norm_med}R")
        print(f"{name:<16}: " + ", ".join(parts))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pose_detector のキーポイント・角度精度を評価する")
    parser.add_argument("--gt", type=Path, default=DEFAULT_GT_PATH, help="正解JSONのパス")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH, help="ONNXモデルのパス")
    parser.add_argument("--category", default=None, help="特定カテゴリのみ評価する")
    parser.add_argument("-o", "--out", type=Path, default=None, help="JSONレポート出力先")
    args = parser.parse_args(argv)

    if not args.gt.is_file():
        print(f"ERROR: GT JSON が見つかりません: {args.gt}", file=sys.stderr)
        return 1
    if not args.model.is_file():
        print(f"ERROR: ONNX モデルが見つかりません: {args.model}", file=sys.stderr)
        return 1

    entries = load_gt_entries(args.gt)
    report = evaluate_dataset(entries, args.model, gt_dir=args.gt.parent, category=args.category)
    print_summary(report["summary"])

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"\nWrote report: {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
