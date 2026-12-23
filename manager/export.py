import csv  # CSVファイルを読み書きするための標準ライブラリを呼び出す
import json
import os
import tempfile
from datetime import datetime, time, timezone
from pathlib import Path

from manager.ingest import UNKNOWN_DEVICE


def write_report_csv(rows, columns, stream):
    """Write only the report's public columns to an already opened stream."""
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)


def filter_readings(readings, device_name=None, date_from=None, date_to=None, inspection_id=None):
    """記録リストを機器名と日付範囲で絞り込む。"""
    start = datetime.combine(date_from, time.min) if date_from else None
    end = datetime.combine(date_to, time.max) if date_to else None

    result = []
    for reading in readings:
        if inspection_id is not None and (_field(reading, "inspection_id") or "") != inspection_id:
            continue
        if device_name not in (None, "すべて") and reading.device_name != device_name:
            continue

        timestamp = _reading_time(reading)
        if start and timestamp < start:
            continue
        if end and timestamp > end:
            continue
        result.append(reading)
    return result


def inspection_options(readings):
    """巡回のID・表示名・記録件数を返す。選択値には表示名を使わない。"""
    groups = {}
    for reading in readings:
        inspection_id = _field(reading, "inspection_id")
        if inspection_id:
            group = groups.setdefault(inspection_id, [None, 0])
            group[0] = group[0] or _field(reading, "inspection_name")
            group[1] += 1
    return [(key, name or key, count) for key, (name, count) in sorted(groups.items())]


def inspection_devices(readings):
    """選択した巡回の記録を機器ID単位にまとめる（欠落IDは一行）。"""
    groups = {}
    sources = {"qr": "スマホ(QR)", "sidecar_qr": "スマホ(QR)",
               "manual": "スマホ(手入力)", "sidecar_manual": "スマホ(手入力)",
               "list": "スマホ(一覧)", "sidecar_list": "スマホ(一覧)",
               "pc_qr": "PC(画像のQR)"}
    for reading in readings:
        device_id = _field(reading, "device_id") or None
        group = groups.setdefault(device_id, {"機器ID": device_id or "機器IDなし", "機器名": [],
                                               "写真の枚数": 0, "最後の撮影時刻": None, "情報の出所": []})
        group["写真の枚数"] += 1
        name = _field(reading, "device_name")
        if name and name != UNKNOWN_DEVICE and name not in group["機器名"]:
            group["機器名"].append(name)
        captured_at = _field(reading, "captured_at")
        if captured_at and (group["最後の撮影時刻"] is None or
                            _reading_time({"captured_at": captured_at}) >
                            _reading_time({"captured_at": group["最後の撮影時刻"]})):
            group["最後の撮影時刻"] = captured_at
        source = sources.get(_field(reading, "device_id_source"), "なし") if device_id else "なし"
        if source not in group["情報の出所"]:
            group["情報の出所"].append(source)
    return [{**group, "機器名": "、".join(group["機器名"]) or "未設定",
             "情報の出所": "、".join(sorted(group["情報の出所"]))}
            for _, group in sorted(groups.items(), key=lambda item: (item[0] is None, item[0] or ""))]


def _field(reading, *names, **kwargs):
    """新旧どちらのレコード型からも値を取れるようにする。

    確定スキーマ(manager/record.py の Reading)とDB層(manager/storage.py の
    MeterReading)でフィールド名が違う箇所がある（captured_at / timestamp、
    reading_id / id、status / stage）。app.py は DB層の型を渡すため、
    片方の名前だけを直接参照すると AttributeError で画面が落ちる
    （2026-09-13、履歴画面のグラフとCSV出力で実際に発生した）。
    名前を順に試し、最初に見つかった値を返す。
    """
    default = kwargs.get("default")
    for name in names:
        value = reading.get(name) if isinstance(reading, dict) else getattr(reading, name, None)
        if value is not None:
            return value
    return default


def _reading_time(reading):
    timestamp = datetime.fromisoformat(_field(reading, "captured_at", "received_at", "timestamp"))
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    return timestamp


def export_to_csv(readings, output_path):
    """記録リストをCSVファイルへ出力する。"""
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        # ヘッダー行（確定スキーマに対応）
        writer.writerow(["reading_id", "captured_at", "device_name", "value", "status", "failure_stage", "image_path",
                         "device_id", "device_id_source", "device_id_issue", "pipeline_version", "received_at", "image_rel",
                         "inspection_id", "inspection_name", "route_id"])
        for r in readings:
            writer.writerow([
                _field(r, "reading_id", "id"),
                _field(r, "captured_at"),
                _field(r, "device_name"),
                _field(r, "value"),
                _field(r, "status", "stage"),
                _field(r, "failure_stage"),
                _field(r, "image_path"),
                *[_field(r, field) for field in ("device_id", "device_id_source", "device_id_issue",
                                               "pipeline_version", "received_at", "image_rel",
                                               "inspection_id", "inspection_name", "route_id")],
            ])


def export_to_jsonl(readings, output_path):
    """記録リストをJSON Lines（1行1JSON）ファイルへ出力する。"""
    fields = [
        "reading_id", "local_id", "captured_at", "received_at", "processed_at", "device_name",
        "value", "unit", "status", "input_method", "confidence", "image_path", "image_sha256",
        "failure_stage", "failure_code", "failure_detail", "pipeline_version", "log_path", "overlay_path",
        "device_id", "device_id_source", "device_id_issue", "image_rel", "inspection_id", "inspection_name", "route_id",
    ]
    aliases = {"reading_id": ("id",), "status": ("stage",)}
    with open(output_path, "w", encoding="utf-8") as f:
        for r in readings:
            row_dict = {field: _field(r, field, *aliases.get(field, ())) for field in fields}
            f.write(json.dumps(row_dict, ensure_ascii=False) + "\n")

def group_by_device(readings):
    """記録のリストを機器名ごとの辞書にまとめる。"""
    groups = {}
    for r in readings:
        groups.setdefault(r.device_name, []).append(r)
    return groups


def readings_to_series(readings):
    """
    1つの機器分の記録リストを受け取り、「撮影日時 -> 値」の辞書を作成する。
    value が None の記録（読み取り失敗）は除外する。
    """
    series = {}
    for r in readings:
        if r.value is not None:
            series[_field(r, "captured_at", "timestamp")] = r.value
    return series


def latest_per_device(readings) -> list[dict]:
    """名前のある機器は最新1件、名前のない記録は各1件を採用する。"""
    named = {}
    unnamed = []
    labels = {"ok": "正常", "low_confidence": "要確認", "failed": "失敗"}

    def recency(row):
        return _reading_time(row), row.get("id") or 0

    for reading in readings:
        row = dict(reading) if isinstance(reading, dict) else vars(reading).copy()
        name = (row.get("device_name") or "").strip()
        is_unnamed = not name or name == UNKNOWN_DEVICE
        row["display_name"] = "名前なし" if is_unnamed else name
        # 人が訂正した記録は failed / 要確認扱いにしない（status 自体は変えない）
        label = "正常" if row.get("corrected_value") is not None else labels.get(row.get("status"), "要確認")
        row["status_label"] = "要確認" if is_unnamed and label != "失敗" else label
        if is_unnamed:
            unnamed.append(row)
        elif name not in named or recency(row) > recency(named[name]):
            named[name] = row

    rows = list(named.values()) + unnamed
    rows.sort(key=recency, reverse=True)
    priority = {"失敗": 0, "要確認": 1, "正常": 2}
    rows.sort(key=lambda row: priority[row["status_label"]])
    return rows


def _documents_dir() -> Path:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        from uuid import UUID

        folder_id = (ctypes.c_byte * 16).from_buffer_copy(
            UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le)
        path = ctypes.c_wchar_p()
        try:
            get_folder = ctypes.windll.shell32.SHGetKnownFolderPath
            get_folder.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                   ctypes.POINTER(ctypes.c_wchar_p)]
            get_folder.restype = ctypes.c_long
            if get_folder(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) == 0 and path.value:
                return Path(path.value)
        except (AttributeError, OSError):
            pass
        finally:
            if path:
                free = ctypes.windll.ole32.CoTaskMemFree
                free.argtypes = [ctypes.c_void_p]
                free.restype = None
                free(ctypes.cast(path, ctypes.c_void_p))
    return Path.home() / "Documents"


def export_inspection_csv(rows, out_dir=None, now=None) -> str:
    """採用値を点検CSVへ保存する。同名ファイルは上書きしない。"""
    directory = Path(out_dir) if out_dir is not None else _documents_dir() / "メーター点検"
    directory.mkdir(parents=True, exist_ok=True)
    stem = (now or datetime.now()).strftime("点検_%Y%m%d_%H%M%S")
    destination = None
    temporary = None

    def safe_cell(value):
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                         dir=directory, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            writer = csv.writer(stream, lineterminator="\r\n")
            writer.writerow(["メーター名称", "読み取り値", "訂正値", "採用値", "状態", "取込時刻", "画像参照"])
            for row in rows:
                corrected = row.get("corrected_value")
                writer.writerow([safe_cell(row["display_name"]), safe_cell(row.get("value")), safe_cell(corrected),
                                 safe_cell(corrected if corrected is not None else row.get("value")),
                                 safe_cell(row["status_label"]), safe_cell(row.get("timestamp")),
                                 safe_cell(row.get("image_path"))])
        suffix = 1
        while True:
            candidate = directory / f"{stem}{'_' + str(suffix) if suffix > 1 else ''}.csv"
            try:
                # 同時に書き出されても、他のCSVを置き換えないよう保存名を予約する。
                with candidate.open("x"):
                    pass
                destination = candidate
                break
            except FileExistsError:
                suffix += 1
        os.replace(temporary, destination)
        return str(destination)
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise
