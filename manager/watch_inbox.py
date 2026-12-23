"""
フォルダ監視および既存meter_pipeline呼び出し（SR-03/SR-04/SR-05）の手動検証用スクリプト。
指定フォルダ（デフォルト: incoming/）を監視し、新規画像およびサイドカーJSONを検出して
既存の meter_pipeline を自動実行し、戻り値（成功/失敗結果）を記録・表示します。
Ctrl+C で終了します。
"""
import argparse
import os
import sys
import time
from typing import Any, Dict, Optional

# ルートディレクトリをパスに追加
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from manager.watcher import FolderWatcher
from manager import watcher as watcher_module
from manager.sidecar import SidecarMetadata
from manager.batch import calculate_file_hash
from manager.ingest import apply_sidecar, ingest_result, registered_range
from manager.storage import Storage


def main():
    parser = argparse.ArgumentParser(description="SR-05 フォルダ監視・meter_pipeline呼び出しスクリプト")
    parser.add_argument(
        "--watch-dir",
        default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "incoming"),
        help="監視対象ディレクトリ（デフォルト: リポジトリ直下の incoming/）",
    )
    parser.add_argument(
        "--db",
        default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "manager.db"),
        help="取り込み結果を保存するSQLite DBのパス（デフォルト: リポジトリ直下の manager.db）",
    )
    parser.add_argument(
        "--images-dir",
        default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "images"),
        help="原画像の恒久保存先（デフォルト: リポジトリ直下の images/）",
    )
    parser.add_argument(
        "--overlays-dir",
        default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "overlays"),
        help="中間オーバーレイ画像の保存先（デフォルト: リポジトリ直下の overlays/）",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="DBへ保存せず表示だけ行う（従来の動作）",
    )
    parser.add_argument(
        "--use-vlm",
        action="store_true",
        help="VLM（Ollama）を使用する場合は指定（デフォルトはFalse）",
    )
    parser.add_argument("--pose-model", default=None,
                        help="台帳の範囲と食い違う場合の救済に使う pose ONNX")
    args = parser.parse_args()

    watch_dir = os.path.abspath(args.watch_dir)
    os.makedirs(watch_dir, exist_ok=True)

    print(f"[SR-05 Watcher] 監視フォルダ: {watch_dir}")
    print("[SR-05 Watcher] 画像ファイルを配置すると、meter_pipeline が自動実行されます。")
    print("[SR-05 Watcher] 停止するには Ctrl+C を押してください。")

    storage = None if args.no_save else Storage(args.db)
    if storage:
        print(f"[SR-05 Watcher] 保存先DB: {os.path.abspath(args.db)}")

    detected_count = 0
    initial_scan = True
    processed_hashes = storage.get_processed_hashes() if storage is not None else set()
    skipped_count = 0

    def skip_pipeline_if(img_path: str) -> bool:
        nonlocal skipped_count
        if storage is None:
            return False
        try:
            hashes = processed_hashes if initial_scan else storage.get_processed_hashes()
            skip = calculate_file_hash(img_path) in hashes
        except OSError as exc:
            print(f"[画像ハッシュ] 計算失敗（推論を続行）: {img_path}: {exc}")
            return False
        if skip:
            skipped_count += 1
            print(f"[SR-05 Watcher] 処理済みのため推論を飛ばした: {img_path}")
        return skip

    def on_pipeline_result(img_path: str, sidecar: Optional[SidecarMetadata], result: Dict[str, Any]):
        nonlocal detected_count
        detected_count += 1
        print(f"[SR-05 DETECTED #{detected_count}] 新規画像を検出: {img_path}")
        if sidecar:
            print(f"  [メタデータ] 機器名: {sidecar.device_name}, 真値: {sidecar.operator_value}, メモ: {sidecar.operator_note}")
        else:
            print("  [メタデータ] なし（サイドカーJSON未配置）")

        if storage is not None:
            row_id = ingest_result(storage, img_path, sidecar, result, args.images_dir, args.overlays_dir)
            if row_id is None:
                print("  [DB保存] 重複画像のためスキップしました")
            else:
                print(f"  [DB保存] id={row_id}")
                if initial_scan:
                    processed_hashes.add(calculate_file_hash(img_path))

        stage = result.get("stage")
        val = result.get("value")
        err = result.get("error")

        if stage == "ok":
            print(f"  [パイプライン成功] stage: {stage}, 読み取り値: {val}, 針角度: {result.get('angle_deg')}")
        else:
            print(f"  [パイプライン失敗] stage: {stage}, エラー情報: {err}")

    def on_sidecar_updated(img_path: str, sidecar: SidecarMetadata):
        print(f"[SR-05 サイドカー後着] {img_path} 機器名: {sidecar.device_name}, 真値: {sidecar.operator_value}")
        if storage is not None:
            apply_sidecar(storage, calculate_file_hash(img_path), sidecar)
            print("  [DB保存] 既存記録へ機器名・真値を反映しました（記録は増やしません）")

    def run_with_registry(img_path, sidecar):
        known = registered_range(storage, img_path, sidecar)
        options = {"known_min": known[0], "known_max": known[1]} if known else {}
        if args.pose_model:
            options["pose_model"] = args.pose_model
        return watcher_module.execute_pipeline(img_path, use_vlm=args.use_vlm, **options)

    watcher = FolderWatcher(
        watch_dir=watch_dir,
        on_pipeline_result=on_pipeline_result,
        on_sidecar_updated=on_sidecar_updated,
        auto_run_pipeline=True,
        use_vlm=args.use_vlm,
        skip_pipeline_if=skip_pipeline_if,
        pipeline_runner=run_with_registry,
    )

    initial_images = watcher.scan_existing()
    initial_scan = False
    print(f"[SR-05 Watcher] {len(initial_images)}枚中{skipped_count}枚は処理済みのため推論を飛ばした。")
    if initial_images:
        print(f"[SR-05 Watcher] 既存の画像を {len(initial_images)} 件検出・処理しました。")

    watcher.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[SR-05 Watcher] 監視を停止しています...")
    finally:
        watcher.stop()
        print(f"[SR-05 Watcher] 終了しました。検出画像総数: {len(watcher.detected_images)} 件")


if __name__ == "__main__":
    main()
