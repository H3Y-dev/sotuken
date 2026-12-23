"""同じ機器の別の点検にある直前の採用値を、読み取り時刻と記録ID順で求める。"""
import math

from manager.export import _reading_time


def adopted_value(value, status, corrected):
    """採用値と状態。有限な訂正値があれば採用して failed 扱いにしない（DBは書き換えない）。"""
    if isinstance(corrected, (int, float)) and not isinstance(corrected, bool) and math.isfinite(corrected):
        return float(corrected), 'ok'
    return (None if status == 'failed' else value), status


def previous_values(rows):
    ordered = []
    for row in rows:
        device_id = getattr(row, 'device_id', None)
        if not device_id or device_id.lower() == 'unknown':
            continue
        try:
            stamp = _reading_time(row)
        except (ValueError, TypeError):
            continue
        ordered.append((stamp, row.id, row))
    ordered.sort(key=lambda item: (item[0], item[1]))
    history, result = {}, {}
    for _, row_id, row in ordered:
        device_id = row.device_id
        inspection = getattr(row, 'inspection_id', None)
        earlier = history.setdefault(device_id, [])
        # 撮り直し（同じ点検の記録）は前回値にしない
        result[row_id] = next((v for i, v in reversed(earlier) if not inspection or i != inspection), None)
        value, _ = adopted_value(row.value, row.status, getattr(row, 'corrected_value', None))
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            # 同じ点検が続く間は最新の1件だけ持つ（探索が件数の2乗にならないように）
            if inspection and earlier and earlier[-1][0] == inspection:
                earlier[-1] = (inspection, value)
            else:
                earlier.append((inspection, value))
    return result
