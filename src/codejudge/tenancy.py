"""Owners, API keys, retention, and the audit trail.

A deployment with no API keys behaves as the single-operator product: rows
have a null owner and the operator token still sees every hidden suite.
An owner's key sees hidden material only on rows that owner created.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from codejudge.db import (
    ApiKeyRow,
    AuditEventRow,
    RetentionPolicyRow,
    SubmissionRow,
    utcnow,
)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_api_key(session: Session, owner_id: str) -> str:
    """Store a hash and return the raw token once."""
    if not owner_id or "/" in owner_id or len(owner_id) > 64:
        raise ValueError("owner_id must be a short single path segment")
    raw = "cj_" + secrets.token_urlsafe(24)
    session.add(ApiKeyRow(owner_id=owner_id, token_hash=hash_token(raw)))
    session.flush()
    record_audit(session, owner_id, "api_key.issued", owner_id, None)
    return raw


def resolve_owner(authorization: str | None) -> str | None:
    """Return the owner id for a bearer key, or None when it is not an owner key."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        return None
    from codejudge.db import session_scope

    digest = hash_token(token)
    with session_scope() as session:
        row = session.scalar(
            select(ApiKeyRow).where(ApiKeyRow.token_hash == digest, ApiKeyRow.revoked_at.is_(None))
        )
        return row.owner_id if row else None


def revoke_api_key(session: Session, owner_id: str, token: str) -> bool:
    row = session.scalar(
        select(ApiKeyRow).where(
            ApiKeyRow.owner_id == owner_id,
            ApiKeyRow.token_hash == hash_token(token),
            ApiKeyRow.revoked_at.is_(None),
        )
    )
    if row is None:
        return False
    row.revoked_at = utcnow()
    record_audit(session, owner_id, "api_key.revoked", row.id, None)
    return True


def set_retention(
    session: Session, owner_id: str, *, retain_days: int, keep_scorecard: bool
) -> None:
    if retain_days < 1 or retain_days > 3650:
        raise ValueError("retain_days must be between 1 and 3650")
    row = session.get(RetentionPolicyRow, owner_id)
    if row is None:
        session.add(
            RetentionPolicyRow(
                owner_id=owner_id,
                retain_days=retain_days,
                keep_scorecard=1 if keep_scorecard else 0,
            )
        )
    else:
        row.retain_days = retain_days
        row.keep_scorecard = 1 if keep_scorecard else 0
    record_audit(
        session,
        owner_id,
        "retention.set",
        owner_id,
        {"retain_days": retain_days, "keep_scorecard": keep_scorecard},
    )


def record_audit(
    session: Session,
    owner_id: str | None,
    action: str,
    subject: str,
    detail: dict[str, Any] | None,
) -> None:
    session.add(AuditEventRow(owner_id=owner_id, action=action, subject=subject, detail=detail))


def _scorecard_view(report: dict[str, Any]) -> dict[str, Any]:
    """Drop source-bearing stage logs and keep the scores the leaderboard needs."""
    candidates = []
    for candidate in report.get("candidates") or []:
        scorecard = candidate.get("scorecard") or {}
        candidates.append(
            {
                "label": candidate.get("label"),
                "model": candidate.get("model"),
                "verdict": candidate.get("verdict"),
                "gates_failed": candidate.get("gates_failed") or [],
                "scorecard": scorecard,
                "stages": [],
                "effective_weights": candidate.get("effective_weights") or {},
            }
        )
    return {
        "task_id": report.get("task_id"),
        "task_title": report.get("task_title"),
        "candidates": candidates,
        "ranking": report.get("ranking") or [],
        "weights": report.get("weights") or {},
        "notes": ["source and stage logs removed by retention"],
    }


def apply_retention(session: Session) -> int:
    """Delete stored source and, unless requested, full reports past each owner's window.

    Unowned rows are left alone so a single-operator install does not expire
    its history by surprise.
    """
    now = utcnow()
    changed = 0
    policies = session.scalars(select(RetentionPolicyRow)).all()
    for policy in policies:
        cutoff = now - timedelta(days=policy.retain_days)
        rows = session.scalars(
            select(SubmissionRow).where(
                SubmissionRow.owner_id == policy.owner_id,
                SubmissionRow.finished_at.is_not(None),
                SubmissionRow.finished_at < cutoff,
            )
        ).all()
        for row in rows:
            request = row.request or {}
            if request.get("retained"):
                continue
            labels = [
                c.get("label") for c in request.get("candidates") or [] if isinstance(c, dict)
            ]
            row.request = {"candidates": [{"label": label} for label in labels], "retained": True}
            if row.report and policy.keep_scorecard:
                row.report = _scorecard_view(row.report)
            else:
                row.report = None
            changed += 1
            record_audit(session, policy.owner_id, "retention.applied", row.id, None)
    return changed
