"""学習用 GT と評価用 GT のデータリーク検証スクリプト。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

DEFAULT_TRAIN_GT = Path(r"C:\卒研\合成画像\pose_train_20261214\gt_train.json")
DEFAULT_EVAL_GT = Path(r"C:\卒研\合成画像\テスト用QR付き_20261030\正解_QR付き.json")

SEED_MIN = 2000
SEED_MAX = 9999

APPEARANCE_KEYS = (
    "sweep_deg",
    "dial_color",
    "font",
    "needle_shape",
    "needle_color",
    "number_position",
    "bezel_color",
)


def appearance_tuple(entry: dict[str, Any]) -> tuple[int, str, str, str, str, str, str] | None:
    """エントリから外観7属性のタプルを抽出する。欠損していれば None。"""
    app = entry.get("appearance")
    if not isinstance(app, dict):
        return None
    if not all(k in app for k in APPEARANCE_KEYS):
        return None
    return (
        int(app["sweep_deg"]),
        str(app["dial_color"]),
        str(app["font"]),
        str(app["needle_shape"]),
        str(app["needle_color"]),
        str(app["number_position"]),
        str(app["bezel_color"]),
    )


def condition_signature(entry: dict[str, Any]) -> tuple[Any, ...]:
    """完全一致検査用の条件・外観・劣化キー組のシグネチャを返す。"""
    cond = entry.get("condition") or {}
    degs = entry.get("degradations") or {}
    deg_keys = frozenset(degs.keys()) if isinstance(degs, dict) else frozenset()
    return (
        cond.get("meter_id"),
        cond.get("value_percent"),
        cond.get("camera_yaw"),
        cond.get("camera_pitch"),
        cond.get("lighting"),
        appearance_tuple(entry),
        deg_keys,
    )


def extract_seeds(entry: dict[str, Any]) -> set[int]:
    """トップレベル seed と degradations[*].seed の両方を抽出する。"""
    seeds: set[int] = set()
    if "seed" in entry and entry["seed"] is not None:
        seeds.add(int(entry["seed"]))
    degs = entry.get("degradations") or {}
    if isinstance(degs, dict):
        for v in degs.values():
            if isinstance(v, dict) and "seed" in v and v["seed"] is not None:
                seeds.add(int(v["seed"]))
    return seeds


def file_sha256(path: Path) -> str | None:
    """ファイルが存在すれば SHA-256 hex ダイジェストを返す。"""
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def check_leakage(
    train_entries: list[dict[str, Any]],
    eval_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """学習側・評価側の GT エントリ群を比較し、全リーク項目の検査結果を返す。"""
    train_sigs = {condition_signature(e) for e in train_entries}
    eval_sigs = {condition_signature(e) for e in eval_entries}
    exact_matches = sorted(train_sigs & eval_sigs, key=lambda s: str(s))

    train_vals = {
        e["condition"]["value_percent"]
        for e in train_entries
        if isinstance(e.get("condition"), dict) and "value_percent" in e["condition"]
    }
    eval_vals = {
        e["condition"]["value_percent"]
        for e in eval_entries
        if isinstance(e.get("condition"), dict) and "value_percent" in e["condition"]
    }
    overlapping_value_percents = sorted(train_vals & eval_vals)

    train_apps = {t for e in train_entries if (t := appearance_tuple(e)) is not None}
    eval_apps = {t for e in eval_entries if (t := appearance_tuple(e)) is not None}
    overlapping_appearances = sorted(train_apps & eval_apps)

    train_seeds: set[int] = set()
    for e in train_entries:
        train_seeds |= extract_seeds(e)
    eval_seeds: set[int] = set()
    for e in eval_entries:
        eval_seeds |= extract_seeds(e)

    overlapping_seeds = sorted(train_seeds & eval_seeds)
    out_of_range_train_seeds = sorted(s for s in train_seeds if s < SEED_MIN or s > SEED_MAX)

    train_hashes: dict[str, list[str]] = {}
    for e in train_entries:
        img = e.get("image")
        if img:
            digest = file_sha256(Path(img))
            if digest is not None:
                train_hashes.setdefault(digest, []).append(str(img))

    eval_hashes: dict[str, list[str]] = {}
    for e in eval_entries:
        img = e.get("image")
        if img:
            digest = file_sha256(Path(img))
            if digest is not None:
                eval_hashes.setdefault(digest, []).append(str(img))

    shared_digests = sorted(set(train_hashes) & set(eval_hashes))
    overlapping_image_hashes = [
        {"sha256": d, "train": train_hashes[d], "eval": eval_hashes[d]}
        for d in shared_digests
    ]

    has_leakage = any(
        (
            exact_matches,
            overlapping_value_percents,
            overlapping_appearances,
            overlapping_seeds,
            out_of_range_train_seeds,
            overlapping_image_hashes,
        )
    )

    return {
        "train_count": len(train_entries),
        "eval_count": len(eval_entries),
        "exact_matches": exact_matches,
        "overlapping_value_percents": overlapping_value_percents,
        "overlapping_appearances": overlapping_appearances,
        "overlapping_seeds": overlapping_seeds,
        "out_of_range_train_seeds": out_of_range_train_seeds,
        "overlapping_image_hashes": overlapping_image_hashes,
        "has_leakage": has_leakage,
    }


def load_gt(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"GT JSON not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"GT JSON must be a list: {path}")
    return data


def format_report(report: dict[str, Any]) -> str:
    """検査結果を人間が読めるレポート文字列に整形する。"""
    lines = [
        f"Leakage Check (train={report['train_count']}, eval={report['eval_count']})",
        f"  1. exact condition+appearance+degradations matches: {len(report['exact_matches'])}",
        f"  2. overlapping value_percent: {len(report['overlapping_value_percents'])}",
        f"  3. overlapping appearance 7-tuples: {len(report['overlapping_appearances'])}",
        f"  4a. overlapping seeds: {len(report['overlapping_seeds'])}",
        f"  4b. train seeds outside {SEED_MIN}..{SEED_MAX}: {len(report['out_of_range_train_seeds'])}",
        f"  5. overlapping image SHA-256: {len(report['overlapping_image_hashes'])}",
    ]
    if report["exact_matches"]:
        lines.append(f"     exact_matches detail: {report['exact_matches'][:10]}")
    if report["overlapping_value_percents"]:
        lines.append(f"     overlapping_value_percents detail: {report['overlapping_value_percents']}")
    if report["overlapping_appearances"]:
        lines.append(f"     overlapping_appearances detail: {report['overlapping_appearances'][:10]}")
    if report["overlapping_seeds"]:
        lines.append(f"     overlapping_seeds detail: {report['overlapping_seeds'][:20]}")
    if report["out_of_range_train_seeds"]:
        lines.append(f"     out_of_range_train_seeds detail: {report['out_of_range_train_seeds'][:20]}")
    if report["overlapping_image_hashes"]:
        lines.append(f"     overlapping_image_hashes detail: {report['overlapping_image_hashes'][:5]}")
    lines.append("RESULT: LEAKAGE DETECTED" if report["has_leakage"] else "RESULT: CLEAN (0 leaks)")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check for data leakage between training GT and evaluation GT."
    )
    parser.add_argument("--train", type=Path, default=DEFAULT_TRAIN_GT, help="Path to train GT JSON")
    parser.add_argument("--eval", type=Path, default=DEFAULT_EVAL_GT, help="Path to eval GT JSON")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    train_entries = load_gt(args.train)
    eval_entries = load_gt(args.eval)
    report = check_leakage(train_entries, eval_entries)
    print(format_report(report))
    return 1 if report["has_leakage"] else 0


if __name__ == "__main__":
    sys.exit(main())
