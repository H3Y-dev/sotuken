import unittest
from types import SimpleNamespace

from pc_api.previous_readings import previous_values


class PreviousReadingsTests(unittest.TestCase):
    def test_uses_device_and_time_order_and_corrected_values(self):
        def row(row_id, device, value, status, corrected=None):
            return SimpleNamespace(id=row_id, device_id=device, value=value, status=status,
                                   corrected_value=corrected, captured_at=f'2026-11-16T00:00:0{row_id}',
                                   timestamp=None, received_at=None)
        rows = [row(4, 'A', 8, 'ok'), row(1, 'A', 2, 'ok'),
                row(2, 'B', 99, 'ok'), row(3, 'A', None, 'failed', 0)]
        self.assertEqual(previous_values(rows), {1: None, 2: None, 3: 2, 4: 0})

    def test_failed_without_correction_does_not_replace_last_value(self):
        rows = [SimpleNamespace(id=i, device_id='A', value=v, status=s, corrected_value=None,
                                captured_at=f'2026-11-16T00:00:0{i}', received_at=None, timestamp=None)
                for i, v, s in [(1, 3, 'ok'), (2, None, 'failed'), (3, 4, 'ok')]]
        self.assertEqual(previous_values(rows), {1: None, 2: 3, 3: 3})

    def test_retake_in_same_inspection_is_not_previous_value(self):
        rows = [SimpleNamespace(id=i, device_id='A', value=v, status='ok', corrected_value=None, inspection_id=ins,
                                captured_at=f'2026-11-16T00:00:0{i}', received_at=None, timestamp=None)
                for i, ins, v in [(1, 'x', 1), (2, 'y', 9), (3, 'y', 9), (4, None, 5), (5, None, 6)]]
        self.assertEqual(previous_values(rows), {1: None, 2: 1, 3: 1, 4: 9, 5: 5})
