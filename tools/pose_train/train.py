"""YOLO11n-pose 学習および ONNX エクスポート用 CLI スクリプト（C:\\卒研\\venv-train で実行）。"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_DATA_YAML = Path(r"C:\卒研\pose_dataset\gauge_pose_v1\data.yaml")
DEFAULT_OUT_ONNX = REPO_ROOT / "models" / "gauge_pose.onnx"
DEFAULT_WEIGHTS = "yolo11n-pose.pt"
DEFAULT_PROJECT = Path(r"C:\卒研\pose_runs")
DEFAULT_NAME = "gauge_pose_v1"

DEFAULT_IMGSZ = 640
DEFAULT_EPOCHS = 100
DEFAULT_BATCH = 16
DEFAULT_DEVICE: int | str = 0
DEFAULT_WORKERS = 2
DEFAULT_SEED = 0
DEFAULT_PATIENCE = 30
DEFAULT_MOSAIC = 0.5
DEFAULT_DEGREES = 10.0
DEFAULT_SCALE = 0.3
DEFAULT_HSV_V = 0.3

FORCED_FLIPLR = 0.0  # 必須: 左右反転すると目盛りの時計回り/反時計回りが壊れる
ONNX_OPSET = 17       # onnxruntime 1.19.2 対応範囲（<=21）
JEV_WARMUP_OFF_PATH = Path(r"C:\Users\dorum\.claude\hooks\.jev-warmup-off")


@dataclass(frozen=True)
class VramCheckResult:
    """学習前 VRAM 競合チェックの結果。"""

    ollama_available: bool
    loaded_models: tuple[str, ...]
    warmup_off_exists: bool
    messages: tuple[str, ...]


def normalize_device(device: int | str) -> int | str:
    """'0' のような非負整数文字列を int に正規化し、'cpu' 等はそのまま返す。"""
    if isinstance(device, bool):
        raise ValueError(f"Invalid device: {device!r}")
    if isinstance(device, int):
        if device < 0:
            raise ValueError(f"Device index must be non-negative: {device}")
        return device
    text = str(device).strip()
    if not text:
        raise ValueError("Device must not be empty")
    if text.isdigit():
        return int(text)
    return text


def build_train_kwargs(
    data: str | Path,
    epochs: int = DEFAULT_EPOCHS,
    imgsz: int = DEFAULT_IMGSZ,
    batch: int = DEFAULT_BATCH,
    device: int | str = DEFAULT_DEVICE,
    *,
    workers: int = DEFAULT_WORKERS,
    seed: int = DEFAULT_SEED,
    deterministic: bool = True,
    patience: int = DEFAULT_PATIENCE,
    mosaic: float = DEFAULT_MOSAIC,
    degrees: float = DEFAULT_DEGREES,
    scale: float = DEFAULT_SCALE,
    hsv_v: float = DEFAULT_HSV_V,
    project: str | Path = DEFAULT_PROJECT,
    name: str = DEFAULT_NAME,
    exist_ok: bool = True,
) -> dict[str, Any]:
    """設計書 §5 B2 に準拠した YOLO.train キーワード引数を組み立てる。

    fliplr は計器の回転方向（zero_pt / full_pt）を保つため常に 0.0 に固定する。
    """
    if epochs <= 0:
        raise ValueError(f"epochs must be positive, got {epochs}")
    if imgsz <= 0:
        raise ValueError(f"imgsz must be positive, got {imgsz}")
    if batch <= 0:
        raise ValueError(f"batch must be positive, got {batch}")
    if workers < 0:
        raise ValueError(f"workers must be non-negative, got {workers}")
    if patience < 0:
        raise ValueError(f"patience must be non-negative, got {patience}")
    if not name or not str(name).strip():
        raise ValueError("name must not be empty")

    return {
        "data": str(Path(data)),
        "imgsz": int(imgsz),
        "epochs": int(epochs),
        "batch": int(batch),
        "device": normalize_device(device),
        "workers": int(workers),
        "seed": int(seed),
        "deterministic": bool(deterministic),
        "patience": int(patience),
        "fliplr": FORCED_FLIPLR,
        "mosaic": float(mosaic),
        "degrees": float(degrees),
        "scale": float(scale),
        "hsv_v": float(hsv_v),
        "project": str(Path(project)),
        "name": str(name),
        "exist_ok": bool(exist_ok),
    }


def build_export_kwargs(imgsz: int = DEFAULT_IMGSZ) -> dict[str, Any]:
    """設計書 §5 B2 に準拠した ONNX エクスポート引数を組み立てる。"""
    if imgsz <= 0:
        raise ValueError(f"imgsz must be positive, got {imgsz}")
    return {
        "format": "onnx",
        "imgsz": int(imgsz),
        "opset": ONNX_OPSET,
        "dynamic": False,
        "simplify": False,
    }


def check_ollama_vram(warmup_off_path: Path = JEV_WARMUP_OFF_PATH) -> VramCheckResult:
    """設計書 §11 に沿って `ollama ps` と `.jev-warmup-off` の状態を確認し、注意メッセージを返す。"""
    messages: list[str] = []
    warmup_off_exists = warmup_off_path.exists()
    if not warmup_off_exists:
        messages.append(
            f"[WARN] 8GB VRAM 競合対策 (§11): {warmup_off_path} が未作成です。"
            "学習前に空ファイルを作成して jev フックによる qwen3-vl:4b-instruct 再読み込みを防ぎ、"
            "完了後に削除してください。"
        )

    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        messages.append(
            "[INFO] `ollama` コマンドが見つからないため `ollama ps` を自動確認できません。"
            "8GB VRAM 競合を防ぐため、学習前に `ollama ps` が空であることを確認してください。"
        )
        return VramCheckResult(
            ollama_available=False,
            loaded_models=(),
            warmup_off_exists=warmup_off_exists,
            messages=tuple(messages),
        )

    try:
        proc = subprocess.run(
            [ollama_bin, "ps"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        messages.append(
            f"[WARN] `ollama ps` の実行に失敗しました ({exc})。"
            "学習前に `ollama ps` が空であること（必要なら `ollama stop qwen3-vl:4b-instruct`）を確認してください。"
        )
        return VramCheckResult(
            ollama_available=True,
            loaded_models=(),
            warmup_off_exists=warmup_off_exists,
            messages=tuple(messages),
        )

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        messages.append(
            f"[WARN] `ollama ps` が終了コード {proc.returncode} を返しました ({err})。"
            "学習前に `ollama ps` が空であることを確認してください。"
        )
        return VramCheckResult(
            ollama_available=True,
            loaded_models=(),
            warmup_off_exists=warmup_off_exists,
            messages=tuple(messages),
        )

    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    # 1行目はヘッダ (NAME ID SIZE PROCESSOR ...)。2行目以降がロード済みモデル。
    model_lines = lines[1:] if len(lines) > 1 else []
    loaded_models = tuple(line.split()[0] for line in model_lines if line.split())
    if loaded_models:
        models_str = ", ".join(loaded_models)
        messages.append(
            f"[WARN] `ollama ps` にモデルが読み込まれています: {models_str}。"
            "8GB VRAM 競合を防ぐため、学習前に `ollama stop qwen3-vl:4b-instruct` 等で解放してください。"
        )
    else:
        messages.append("[INFO] `ollama ps` は空です（VRAM 競合なし）。")

    return VramCheckResult(
        ollama_available=True,
        loaded_models=loaded_models,
        warmup_off_exists=warmup_off_exists,
        messages=tuple(messages),
    )


def _import_yolo() -> Any:
    """ultralytics を遅延 import して YOLO クラスを返す。"""
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError(
            "ultralytics is not installed in this Python environment. "
            "Run training with C:\\卒研\\venv-train\\Scripts\\python.exe."
        ) from exc
    return YOLO


def _resolve_save_dir(model: Any, train_result: Any, train_kwargs: dict[str, Any]) -> Path:
    """学習後の run ディレクトリを特定する。"""
    trainer = getattr(model, "trainer", None)
    for candidate in (
        getattr(trainer, "save_dir", None),
        getattr(train_result, "save_dir", None),
    ):
        if candidate:
            return Path(candidate)
    return Path(train_kwargs["project"]) / str(train_kwargs["name"])


def train_and_export(
    *,
    weights: str = DEFAULT_WEIGHTS,
    train_kwargs: dict[str, Any],
    export_kwargs: dict[str, Any],
    out_onnx: Path = DEFAULT_OUT_ONNX,
) -> Path:
    """YOLO11n-pose の学習と ONNX エクスポートを実行し、出力先パスへコピーする。"""
    data_path = Path(train_kwargs["data"])
    if not data_path.is_file():
        raise FileNotFoundError(f"data.yaml not found: {data_path}")

    yolo_cls = _import_yolo()

    model = yolo_cls(weights)
    train_result = model.train(**train_kwargs)

    save_dir = _resolve_save_dir(model, train_result, train_kwargs)
    best_pt = save_dir / "weights" / "best.pt"
    if not best_pt.is_file():
        raise FileNotFoundError(f"Trained weights not found: {best_pt}")

    best_model = yolo_cls(str(best_pt))
    exported = best_model.export(**export_kwargs)

    src_onnx = Path(exported) if exported else best_pt.with_suffix(".onnx")
    if not src_onnx.is_file():
        fallback_onnx = best_pt.with_suffix(".onnx")
        if fallback_onnx.is_file():
            src_onnx = fallback_onnx
        else:
            raise FileNotFoundError(f"Exported ONNX model not found: {src_onnx}")

    out_onnx = Path(out_onnx)
    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    if src_onnx.resolve() != out_onnx.resolve():
        shutil.copy2(src_onnx, out_onnx)
    return out_onnx


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train YOLO11n-pose on gauge dataset and export ONNX (opset=17)."
    )
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_YAML, help="Path to data.yaml")
    parser.add_argument("--weights", type=str, default=DEFAULT_WEIGHTS, help="Initial pose weights")
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS, help="Training epochs (default: 100)")
    parser.add_argument("--imgsz", type=int, default=DEFAULT_IMGSZ, help="Input image size (default: 640)")
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH, help="Batch size (default: 16)")
    parser.add_argument("--device", type=str, default=str(DEFAULT_DEVICE), help="CUDA device or 'cpu' (default: 0)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="DataLoader workers (default: 2)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Random seed (default: 0)")
    parser.add_argument("--patience", type=int, default=DEFAULT_PATIENCE, help="Early stopping patience (default: 30)")
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT, help="Training runs root directory")
    parser.add_argument("--name", type=str, default=DEFAULT_NAME, help="Run name")
    parser.add_argument("--out-onnx", type=Path, default=DEFAULT_OUT_ONNX, help="Destination ONNX path")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate arguments and print resolved training/export config without running training",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    train_kwargs = build_train_kwargs(
        data=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        workers=args.workers,
        seed=args.seed,
        patience=args.patience,
        project=args.project,
        name=args.name,
    )
    export_kwargs = build_export_kwargs(imgsz=args.imgsz)
    vram_check = check_ollama_vram()

    for msg in vram_check.messages:
        stream = sys.stderr if msg.startswith("[WARN]") else sys.stdout
        print(msg, file=stream)

    if args.dry_run:
        summary = {
            "dry_run": True,
            "weights": args.weights,
            "data_exists": Path(train_kwargs["data"]).is_file(),
            "train_kwargs": train_kwargs,
            "export_kwargs": export_kwargs,
            "out_onnx": str(args.out_onnx),
            "ollama_loaded_models": list(vram_check.loaded_models),
            "warmup_off_exists": vram_check.warmup_off_exists,
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    out_path = train_and_export(
        weights=args.weights,
        train_kwargs=train_kwargs,
        export_kwargs=export_kwargs,
        out_onnx=args.out_onnx,
    )
    print(f"Exported ONNX model to: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
