"""Evaluation worker: claims queued submissions and runs them in the sandbox.

The API process never executes candidate code; it only enqueues. Run one or
more workers on hosts that have Docker access::

    codejudge worker
"""

from __future__ import annotations

import logging
import os
import socket
import time
import traceback

from codejudge.config import Settings, get_settings
from codejudge.db import (
    SubmissionRow,
    claim_next,
    finish_submission,
    refresh_lease,
    requeue_stale,
    session_scope,
)
from codejudge.models import Candidate, Task
from codejudge.pipeline import evaluate
from codejudge.sandbox import Sandbox, get_sandbox
from codejudge.stages.llm_review import ReviewFn

log = logging.getLogger(__name__)


class LostLease(Exception):
    """This worker no longer owns the running submission."""


def log_runtime(settings: Settings) -> None:
    if settings.database_url.startswith("sqlite"):
        log.warning(
            "SQLite does not support multiple workers; use PostgreSQL for more than one worker"
        )


def process(row_id: str, sandbox: Sandbox, review_fn: ReviewFn | None = None) -> None:
    with session_scope() as s:
        row = s.get(SubmissionRow, row_id)
        assert row is not None
        worker_id = row.worker_id or ""
        task = Task.model_validate(row.task_spec)
        candidates = [Candidate.model_validate(c) for c in row.request["candidates"]]
        stages = row.request.get("stages")
        github = row.github

    def beat(_label: str, _result: object) -> None:
        with session_scope() as s:
            if not refresh_lease(s, row_id, worker_id):
                raise LostLease(row_id)

    try:
        report = evaluate(
            task,
            candidates,
            sandbox,
            selected_stages=stages,
            review_fn=review_fn,
            progress=beat,
        )
        status, payload, error = "completed", report.model_dump(mode="json"), None
    except LostLease:
        log.warning("submission %s lost its lease; leaving it for the new owner", row_id)
        return
    except Exception as exc:
        log.exception("submission %s failed", row_id)
        status, payload = "failed", None
        error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"
    with session_scope() as s:
        wrote = finish_submission(s, row_id, worker_id, status=status, report=payload, error=error)
    if not wrote:
        log.warning("submission %s completion discarded; another worker owns it", row_id)
        return
    if github and status == "completed" and payload is not None:
        from codejudge.api.github import post_results

        try:
            post_results(github, payload, row_id)
        except Exception:
            log.exception("failed to post GitHub results for %s", row_id)
        if github.get("checks"):
            from codejudge.api.checks import complete_check_run, create_check_run

            try:
                check_id = github.get("check_run_id")
                if not isinstance(check_id, int):
                    check_id = create_check_run(github["repo"], github["sha"])
                complete_check_run(
                    github["repo"], check_id, payload, fail_under=github.get("fail_under")
                )
            except Exception:
                log.exception("failed to complete GitHub check run for %s", row_id)


def run_once(sandbox: Sandbox | None = None, review_fn: ReviewFn | None = None) -> int:
    """Drain the queue; returns the number of submissions processed."""
    sandbox = sandbox or get_sandbox()
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    n = 0
    with session_scope() as s:
        if requeued := requeue_stale(s):
            log.warning("requeued %d stale submission(s)", requeued)
    while True:
        with session_scope() as s:
            row = claim_next(s, worker_id)
            row_id = row.id if row else None
        if row_id is None:
            return n
        log.info("processing submission %s", row_id)
        process(row_id, sandbox, review_fn)
        n += 1


def run_forever(once: bool = False) -> None:
    settings = get_settings()
    sandbox = get_sandbox(settings)
    sandbox.check()
    log_runtime(settings)
    log.info("worker started (sandbox=%s)", sandbox.name)
    while True:
        run_once(sandbox)
        if once:
            return
        time.sleep(settings.worker_poll_seconds)
