import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from codejudge.config import get_settings
from codejudge.db import SubmissionRow, claim_next, requeue_stale, session_scope, utcnow
from codejudge.worker import log_runtime


def _enqueue(n: int) -> None:
    with session_scope() as s:
        for _ in range(n):
            s.add(SubmissionRow(task_id="t", task_spec={}, request={"candidates": []}))


def test_each_submission_claimed_exactly_once():
    _enqueue(20)

    def worker(i: int) -> list[str]:
        got = []
        while True:
            with session_scope() as s:
                row = claim_next(s, f"w{i}")
                if row is None:
                    return got
                got.append(row.id)

    with ThreadPoolExecutor(4) as pool:
        claimed = [x for xs in pool.map(worker, range(4)) for x in xs]
    assert len(claimed) == 20 and len(set(claimed)) == 20


def test_stale_running_jobs_are_requeued():
    _enqueue(1)
    with session_scope() as s:
        row = claim_next(s, "dead-worker")
        assert row is not None
        row.started_at = utcnow() - timedelta(hours=2)
        row.lease_expires_at = utcnow() - timedelta(seconds=1)
    with session_scope() as s:
        assert requeue_stale(s) == 1
        assert claim_next(s, "alive") is not None


def test_live_lease_is_not_requeued():
    _enqueue(1)
    with session_scope() as s:
        row = claim_next(s, "busy")
        assert row is not None
        row.started_at = utcnow() - timedelta(hours=2)
    with session_scope() as s:
        assert requeue_stale(s) == 0
        assert claim_next(s, "other") is None


def test_only_the_owner_can_finish():
    from codejudge.db import finish_submission

    _enqueue(1)
    with session_scope() as s:
        row = claim_next(s, "worker-a")
        assert row is not None
        row_id = row.id
        row.lease_expires_at = utcnow() - timedelta(seconds=1)
    with session_scope() as s:
        assert requeue_stale(s) == 1
        stolen = claim_next(s, "worker-b")
        assert stolen is not None and stolen.id == row_id
    with session_scope() as s:
        assert (
            finish_submission(
                s, row_id, "worker-a", status="completed", report={"no": 1}, error=None
            )
            is False
        )
    with session_scope() as s:
        row = s.get(SubmissionRow, row_id)
        assert row is not None and row.status == "running" and row.worker_id == "worker-b"
        assert finish_submission(
            s, row_id, "worker-b", status="completed", report={"ok": 1}, error=None
        )
    with session_scope() as s:
        row = s.get(SubmissionRow, row_id)
        assert row is not None and row.status == "completed" and row.report == {"ok": 1}


def test_sqlite_worker_warns_about_multiple_workers(caplog):
    caplog.set_level(logging.WARNING, logger="codejudge.worker")
    log_runtime(get_settings())
    assert "SQLite does not support multiple workers" in caplog.text
