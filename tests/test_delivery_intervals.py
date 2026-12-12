from datetime import datetime, timedelta, timezone

from signalflex.ai_api import job_summary


def test_receipt_distinguishes_source_age_processing_and_review_delay():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    job = dict.fromkeys('method model output_kind last_error next_attempt_at'.split())
    job.update(id=1, created_at=start, updated_at=start, source_label='Sample', status='delivered',
               has_image=True, issues=[], attempts=1, origin='restricted_source', own_channel=False,
               posted_at=start - timedelta(seconds=3), processing_started_at=start,
               processing_completed_at=start + timedelta(seconds=5),
               delivered_at=start + timedelta(seconds=6.25), destination_message_ids=[1])
    result = job_summary(job)
    assert result['processing_seconds'] == 5
    assert result['after_processing_seconds'] == 1.25
    assert result['end_to_end_seconds'] == 9.25
    for missing in (None, start - timedelta(seconds=9)):
        result = job_summary(dict(job, delivered_at=missing))
        assert result['after_processing_seconds'] is None
        assert result['end_to_end_seconds'] is None
    legacy = job_summary(dict(job, processing_completed_at=None))
    assert legacy['after_processing_seconds'] is None
    assert legacy['end_to_end_seconds'] == 9.25
