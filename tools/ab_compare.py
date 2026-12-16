"""2つの評価レポートを画像ごとに比較する A/B 比較 CLI。

evaluate.py の {'results': [...]} 形式と、tools/eval_front_main.py の
{'rows': [...]} 形式の両方を受け付ける。

使い方:
    venv\\Scripts\\python.exe tools\\ab_compare.py A.json B.json
    venv\\Scripts\\python.exe tools\\ab_compare.py A.json B.json --gt 正解.json

判定:
    改善   : |誤差B| < |誤差A| - 0.05%FS、または ±2.5%FS の合否が不合格→合格
    悪化   : |誤差B| > |誤差A| + 0.05%FS、または ±2.5%FS の合否が合格→不合格
    同じ   : 上記以外
    片側なし: 比較対象の画像が一方のレポートに無い
終了コード: 悪化が1件以上あれば 1。
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
import sys
from typing import Any

REGRESSION_EPS_FS = 0.05
TOLERANCE_FS = 2.5


def load_rows(path: Path) -> list[dict[str, Any]]:
    """レポート JSON から results / rows / list のいずれかを取り出す。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        rows = data.get("results")
        if rows is None:
            rows = data.get("rows")
        if isinstance(rows, list):
            return rows
    if isinstance(data, list):
        return data
    raise ValueError(f"未対応のレポート形式です: {path}")


def load_categories(gt_path: Path) -> dict[str, str]:
    """正解 JSON から image -> category を引く（無ければ unknown）。"""
    data = json.loads(gt_path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        entries = data.get("entries") or data.get("images") or []
    else:
        entries = data
    categories: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        condition = entry.get("condition") or {}
        category = condition.get("category") or entry.get("category") or "unknown"
        categories[str(entry.get("image"))] = str(category)
    return categories


def _error(row: dict[str, Any] | None) -> float | None:
    if row is None:
        return None
    err = row.get("reference_error")
    if err is None:
        err = row.get("relative_error")
    if err is None:
        return None
    try:
        value = abs(float(err))
    except (TypeError, ValueError):
        return None
    return value if value == value else None  # NaN を落とす


def _within(row: dict[str, Any] | None) -> bool:
    return bool(row and row.get("within_tolerance"))


def _verdict(row_a: dict[str, Any] | None, row_b: dict[str, Any] | None) -> str:
    if row_a is None or row_b is None:
        return "片側なし"
    ok_a, ok_b = _within(row_a), _within(row_b)
    if ok_a and not ok_b:
        return "悪化"
    if ok_b and not ok_a:
        return "改善"
    err_a, err_b = _error(row_a), _error(row_b)
    if err_a is None and err_b is not None:
        return "改善"
    if err_b is None and err_a is not None:
        return "悪化"
    if err_a is None and err_b is None:
        return "同じ"
    if err_b > err_a + REGRESSION_EPS_FS:
        return "悪化"
    if err_a > err_b + REGRESSION_EPS_FS:
        return "改善"
    return "同じ"


def _metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    errors = [e for e in (_error(r) for r in rows) if e is not None]
    return {
        "total": len(rows),
        "within_2_5_fs": sum(1 for e in errors if e <= 2.5),
        "within_5_0_fs": sum(1 for e in errors if e <= 5.0),
        "mean_fs": statistics.mean(errors) if errors else None,
        "median_fs": statistics.median(errors) if errors else None,
        "max_fs": max(errors) if errors else None,
    }


def _delta(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return b - a


def _fmt(value: float | None, spec: str = "{:.2f}") -> str:
    return spec.format(value) if value is not None else "-"


def compare(report_a: Path, report_b: Path, gt_path: Path | None = None) -> int:
    rows_a = load_rows(report_a)
    rows_b = load_rows(report_b)
    by_a = {str(r.get("image")): r for r in rows_a}
    by_b = {str(r.get("image")): r for r in rows_b}
    order = list(by_a) + [image for image in by_b if image not in by_a]

    comparisons: list[dict[str, Any]] = []
    for image in order:
        row_a, row_b = by_a.get(image), by_b.get(image)
        comparisons.append({
            "image": image,
            "value_a": row_a.get("value") if row_a else None,
            "value_b": row_b.get("value") if row_b else None,
            "err_a": _error(row_a),
            "err_b": _error(row_b),
            "verdict": _verdict(row_a, row_b),
        })

    improvements = [c for c in comparisons if c["verdict"] == "改善"]
    regressions = [c for c in comparisons if c["verdict"] == "悪化"]
    same = [c for c in comparisons if c["verdict"] == "同じ"]
    missing = [c for c in comparisons if c["verdict"] == "片側なし"]

    print("=== A/B 比較 ===")
    print(f"A: {report_a}")
    print(f"B: {report_b}")
    print(f"比較 {len(comparisons)} 件 / 改善 {len(improvements)} / 悪化 {len(regressions)}"
          f" / 同じ {len(same)} / 片側なし {len(missing)}")

    if regressions:
        print("\n[悪化した画像]")
        for c in regressions:
            print(f"  {Path(c['image']).name}: {_fmt(c['err_a'])}%FS -> {_fmt(c['err_b'])}%FS")

    if missing:
        print("\n[片側にしか無い画像]")
        for c in missing:
            print(f"  {Path(c['image']).name}")

    metrics_a = _metrics(rows_a)
    metrics_b = _metrics(rows_b)
    print("\n[差分サマリー]  指標: A -> B (B-A)")
    for key, label, spec in (
        ("within_2_5_fs", "±2.5%FS", "{}"),
        ("within_5_0_fs", "±5.0%FS", "{}"),
        ("mean_fs", "mean", "{:.3f}"),
        ("median_fs", "median", "{:.3f}"),
        ("max_fs", "max", "{:.3f}"),
    ):
        a_val, b_val = metrics_a[key], metrics_b[key]
        delta = _delta(a_val, b_val)
        a_txt = _fmt(a_val, spec) if a_val is not None else "-"
        b_txt = _fmt(b_val, spec) if b_val is not None else "-"
        delta_txt = _fmt(delta, "{:+.3f}")
        print(f"  {label:<8}: {a_txt} -> {b_txt} ({delta_txt})")

    if gt_path is not None:
        categories = load_categories(gt_path)
        per_category: dict[str, dict[str, int]] = {}
        for c in comparisons:
            if c["verdict"] == "片側なし":
                continue
            category = categories.get(c["image"], "unknown")
            bucket = per_category.setdefault(
                category, {"改善": 0, "悪化": 0, "同じ": 0})
            bucket[c["verdict"]] += 1
        print("\n[カテゴリ別]")
        for category in sorted(per_category):
            bucket = per_category[category]
            print(f"  {category}: 改善 {bucket['改善']} / 悪化 {bucket['悪化']}"
                  f" / 同じ {bucket['同じ']}")

    return 1 if regressions else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="2つの評価レポートを画像ごとに比較する")
    parser.add_argument("report_a", type=Path, help="比較元のレポート JSON")
    parser.add_argument("report_b", type=Path, help="比較先のレポート JSON")
    parser.add_argument("--gt", type=Path, default=None,
                        help="正解 JSON（カテゴリ別に集計する）")
    args = parser.parse_args(argv)
    return compare(args.report_a, args.report_b, args.gt)


if __name__ == "__main__":
    sys.exit(main())
