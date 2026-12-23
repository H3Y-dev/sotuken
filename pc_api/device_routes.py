"""Device registry routes for PC API."""
from urllib.parse import unquote
from io import BytesIO, StringIO
import csv
from datetime import datetime, timezone

from manager.devices import (
    DeviceConflict,
    create_device,
    list_devices,
    update_device,
    get_device,
    validate_device_fields,
)
from manager.qr_label import make_label_sheet, validate_device_id
from pc_api.server import APIError

_MAX_DEVICES = 1000
_INPUT_KEYS = frozenset((
    'device_name',
    'unit',
    'min_value',
    'max_value',
    'tolerance_min',
    'tolerance_max',
))
_CREATE_KEYS = _INPUT_KEYS | frozenset(('device_id',))


def _csv_error_message(exc):
    message = str(exc)
    if any(ord(ch) > 127 for ch in message):
        return message
    if 'scale range' in message or 'min_value' in message or 'max_value' in message:
        return '目盛り範囲を確認してください。'
    if 'tolerance' in message:
        return '許容範囲を確認してください。'
    if 'device_id' in message or 'device ID' in message:
        return '機器IDを確認してください。'
    if 'device_name' in message or 'device name' in message:
        return '機器名を確認してください。'
    if 'unit' in message:
        return '単位を確認してください。'
    return '数値または入力内容を確認してください。'


def import_device_csv(storage, body):
    """Preview and atomically import a CSV, rejecting existing IDs and all errors."""
    if not isinstance(body, dict) or set(body) != {'csv', 'apply'} or not isinstance(body['csv'], str) or not isinstance(body['apply'], bool):
        raise APIError(400, 'invalid_request')
    text = body['csv'].removeprefix('\ufeff')
    errors, valid = [], []
    reader = csv.DictReader(StringIO(text, newline=''), strict=True)
    try:
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not {'device_id', 'device_name'}.issubset(headers) or set(headers) - _CREATE_KEYS:
            return {'errors': [{'line': 1, 'message': '列名を確認してください。device_id と device_name が必要です。'}], 'count': 0, 'applied': False}
        # ",,," のような全部空の行は飛ばす（余分な列は list で入る）
        rows = [(reader.line_num, row) for row in reader if any(any(v or '') for v in row.values())]
    except csv.Error:
        return {'errors': [{'line': reader.line_num, 'message': 'CSVの形式が不正です。'}], 'count': 0, 'applied': False}
    if not rows or len(rows) > _MAX_DEVICES:
        return {'errors': [{'line': 1, 'message': 'データは1〜1000行にしてください。'}], 'count': 0, 'applied': False}
    with storage.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        existing = {row[0].lower() for row in conn.execute('SELECT device_id FROM devices')}
        seen = set()
        for line, row in rows:
            device_id = row.get('device_id')
            try:
                if None in row:
                    raise ValueError('列の数が一致しません')
                validate_device_id(device_id)
                key = device_id.lower()
                if key in seen:
                    raise ValueError('CSV内で機器IDが重複しています')
                seen.add(key)
                if key in existing:
                    raise ValueError('機器IDは既に登録されています')
                fields = {key: (row.get(key) or None) for key in _INPUT_KEYS}
                for key in ('min_value', 'max_value', 'tolerance_min', 'tolerance_max'):
                    if fields[key] is not None:
                        fields[key] = float(fields[key])
                values = validate_device_fields(fields)
                valid.append((device_id, values))
            except (ValueError, TypeError) as exc:
                errors.append({'line': line, 'message': _csv_error_message(exc)})
        if errors:
            return {'errors': errors, 'count': len(valid), 'applied': False}
        if len(existing) + len(valid) > _MAX_DEVICES:
            return {'errors': [{'line': 1, 'message': '登録機器は1000件以内にしてください。'}], 'count': len(valid), 'applied': False}
        if body['apply']:
            now = datetime.now(timezone.utc).isoformat()
            cols = ('device_name', 'unit', 'min_value', 'max_value', 'tolerance_min', 'tolerance_max')
            for device_id, values in valid:
                conn.execute('INSERT INTO devices (device_id, device_name, unit, min_value, max_value, tolerance_min, tolerance_max, provisional, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)',
                             [device_id, *[values[key] for key in cols], now, now])
    return {'errors': [], 'count': len(valid), 'applied': body['apply']}


def _device_dto(row: dict) -> dict:
    return {
        'device_id': row['device_id'],
        'device_name': row['device_name'],
        'unit': row['unit'],
        'min_value': row['min_value'],
        'max_value': row['max_value'],
        'tolerance_min': row['tolerance_min'],
        'tolerance_max': row['tolerance_max'],
        'provisional': bool(row['provisional']),
    }


def dispatch_devices(storage, method, path, body):
    """Dispatch authenticated /api/v1/devices* requests."""
    if path == '/api/v1/devices/import' and method == 'POST':
        return 200, import_device_csv(storage, body), None
    if path == '/api/v1/devices/labels.pdf':
        if method != 'POST' or not isinstance(body, dict) or set(body) != {'device_ids'}:
            raise APIError(400, 'invalid_request')
        ids = body['device_ids']
        if (not isinstance(ids, list) or not ids or len(ids) > _MAX_DEVICES
                or any(not isinstance(item, str) for item in ids) or len(set(ids)) != len(ids)):
            raise APIError(422, 'validation_failed')
        devices = []
        for device_id in ids:
            row = get_device(storage, device_id)
            if row is None:
                raise APIError(404, 'not_found')
            devices.append((row['device_id'], row['device_name']))
        output = BytesIO()
        make_label_sheet(devices, output)
        return 200, output.getvalue(), 'application/pdf'
    if path == '/api/v1/devices':
        if method == 'GET':
            rows = list_devices(storage, limit=_MAX_DEVICES + 1)
            if len(rows) > _MAX_DEVICES:
                raise APIError(422, 'validation_failed')
            return 200, {'items': [_device_dto(row) for row in rows]}, None
        if method == 'POST':
            if not isinstance(body, dict) or set(body) != _CREATE_KEYS:
                raise APIError(400, 'invalid_request')
            fields = {key: body[key] for key in _INPUT_KEYS}
            try:
                row = create_device(storage, body['device_id'], fields)
            except DeviceConflict:
                raise APIError(409, 'device_conflict') from None
            except ValueError:
                raise APIError(422, 'validation_failed') from None
            return 201, _device_dto(row), None
        raise APIError(400, 'invalid_request')

    if path.startswith('/api/v1/devices/id-'):
        raw_id = path.removeprefix('/api/v1/devices/id-')
        if '/' in raw_id:
            raise APIError(404, 'not_found')
        if method != 'PUT':
            raise APIError(400, 'invalid_request')
        if not isinstance(body, dict) or set(body) != _INPUT_KEYS:
            raise APIError(400, 'invalid_request')
        device_id = unquote(raw_id)
        try:
            row = update_device(storage, device_id, body)
        except KeyError:
            raise APIError(404, 'not_found') from None
        except ValueError:
            raise APIError(422, 'validation_failed') from None
        return 200, _device_dto(row), None

    raise APIError(404, 'not_found')
