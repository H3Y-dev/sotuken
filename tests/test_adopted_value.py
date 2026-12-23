import unittest

from manager.export import latest_per_device
from pc_api.inspection_progress import summarize_progress


def _meter(**kw):
    base = dict(seq=1, off_route=False, device_id='A', scale=[0, 10], tolerance=[2, 8], stage=4,
                value=None, read_status='failed', corrected_value=None)
    return dict(base, **kw)


def _summary(meter):
    return summarize_progress({'devices': [meter], 'status': {'state': '完了'}})


class AdoptedValueTests(unittest.TestCase):
    def test_corrected_failed_reading_is_judged_by_correction(self):
        s = _summary(_meter(corrected_value=5))
        self.assertEqual((s['fail'], s['warn'], s['recorded'], s['all_ok']), (0, 0, 1, True))

    def test_range_checks_use_correction(self):
        s = _summary(_meter(value=5.0, read_status='ok', corrected_value=20))
        self.assertEqual((s['warn'], s['out_of_tolerance']), (1, 1))
        s = _summary(_meter(value=20.0, read_status='low_confidence', corrected_value=5))
        self.assertEqual((s['warn'], s['out_of_tolerance'], s['all_ok']), (0, 0, True))

    def test_corrected_row_is_not_labelled_failed(self):
        row = dict(id=1, device_name='A', status='failed', corrected_value=5, captured_at='2026-11-01T00:00:00')
        out = latest_per_device([row])[0]
        self.assertEqual((out['status_label'], out['status']), ('正常', 'failed'))
