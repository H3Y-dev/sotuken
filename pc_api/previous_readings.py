"""同じ機器の直前の採用値を、読み取り時刻と記録ID順で求める。"""
import math

from manager.export import _reading_time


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
    previous, result = {}, {}
    for _, row_id, row in ordered:
        device_id = row.device_id
        result[row_id] = previous.get(device_id)
        corrected = getattr(row, 'corrected_value', None)
        value = corrected if corrected is not None else (row.value if row.status != 'failed' else None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            previous[device_id] = value
    return result
