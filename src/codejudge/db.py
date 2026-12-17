"""Persistence: tasks and submissions (the job queue) via SQLAlchemy.

PostgreSQL in production, SQLite for development and tests. The queue claim
is a conditional UPDATE (``status='queued' -> 'running'``) whose rowcount
tells a worker whether it won the race, which is safe on both backends and
with any number of workers.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    String,
    Text,
    create_engine,
    inspect,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from codejudge.config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class SubmissionRow(Base):
    __tablename__ = "submissions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    source: Mapped[str] = mapped_column(String(16), default="api")
    # Task spec snapshot: later edits to a task never change past results.
    task_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    github: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Refreshed by the owning worker. Requeue only after this instant.
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Null on rows created before tenancy, and on operator-owned rows.
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class ApiKeyRow(Base):
    """Bearer token for one owner. The raw token is never stored."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RetentionPolicyRow(Base):
    __tablename__ = "retention_policies"

    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    retain_days: Mapped[int] = mapped_column(Integer, default=30)
    keep_scorecard: Mapped[int] = mapped_column(Integer, default=1)


class AuditEventRow(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(80))
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def get_engine(url: str | None = None) -> Engine:
    """Return the engine for ``url`` or the current settings.

    The cache key is the resolved URL. Caching ``None`` would pin the first
    process to whatever ``DATABASE_URL`` happened to be on the first call.
    """
    return _get_engine(url or get_settings().database_url)


@lru_cache(maxsize=4)
def _get_engine(url: str) -> Engine:
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    apply_migrations(engine)
    return engine


def apply_migrations(engine: Engine) -> None:
    """Create missing tables, then add columns ``create_all`` will not alter in.

    Version 1 adds ``submissions.lease_expires_at``. A database created after
    that column exists on the model still records the version so a later
    migration can see what already ran.
    """
    Base.metadata.create_all(engine)
    _apply_version(engine, 1, [("submissions", "lease_expires_at", "TIMESTAMP")])
    _apply_version(
        engine,
        2,
        [
            ("submissions", "owner_id", "VARCHAR(64)"),
            ("tasks", "owner_id", "VARCHAR(64)"),
        ],
    )


def _applied_versions(engine: Engine) -> set[int]:
    with engine.connect() as conn:
        return {int(row[0]) for row in conn.execute(text("SELECT version FROM schema_migrations"))}


def _apply_version(engine: Engine, version: int, columns: list[tuple[str, str, str]]) -> None:
    if version in _applied_versions(engine):
        return
    for table, column, ddl_type in columns:
        _add_column(engine, table, column, ddl_type)
    with suppress(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (:version, :applied_at)"
            ),
            {"version": version, "applied_at": utcnow()},
        )


def _add_column(engine: Engine, table: str, column: str, ddl_type: str) -> None:
    insp = inspect(engine)
    if table not in set(insp.get_table_names()):
        return
    if column in {col["name"] for col in insp.get_columns(table)}:
        return
    try:
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))
    except (OperationalError, ProgrammingError):
        insp = inspect(engine)
        present = column in {col["name"] for col in insp.get_columns(table)}
        if not present:
            raise


@contextmanager
def session_scope(url: str | None = None) -> Iterator[Session]:
    factory = sessionmaker(bind=get_engine(url), expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def lease_deadline() -> datetime:
    return utcnow() + timedelta(seconds=get_settings().lease_seconds)


def requeue_stale(session: Session) -> int:
    """Return submissions whose lease has expired to the queue.

    A job that is still running keeps its lease by refreshing it. Age of
    ``started_at`` alone does not make a live job eligible.
    """
    now = utcnow()
    res = session.execute(
        update(SubmissionRow)
        .where(
            SubmissionRow.status == "running",
            or_(
                SubmissionRow.lease_expires_at.is_(None),
                SubmissionRow.lease_expires_at < now,
            ),
        )
        .values(status="queued", worker_id=None, started_at=None, lease_expires_at=None)
    )
    session.commit()
    return int(getattr(res, "rowcount", 0) or 0)


def refresh_lease(session: Session, submission_id: str, worker_id: str) -> bool:
    """Extend the lease if this worker still owns the running submission."""
    res = session.execute(
        update(SubmissionRow)
        .where(
            SubmissionRow.id == submission_id,
            SubmissionRow.worker_id == worker_id,
            SubmissionRow.status == "running",
        )
        .values(lease_expires_at=lease_deadline())
    )
    session.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1


def finish_submission(
    session: Session,
    submission_id: str,
    worker_id: str,
    *,
    status: str,
    report: dict[str, Any] | None,
    error: str | None,
) -> bool:
    """Write the terminal state only if this worker still holds the lease."""
    res = session.execute(
        update(SubmissionRow)
        .where(
            SubmissionRow.id == submission_id,
            SubmissionRow.worker_id == worker_id,
            SubmissionRow.status == "running",
        )
        .values(
            status=status,
            report=report,
            error=error,
            finished_at=utcnow(),
            lease_expires_at=None,
        )
    )
    session.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1


def claim_next(session: Session, worker_id: str) -> SubmissionRow | None:
    """Atomically move the oldest queued submission to 'running'."""
    for _ in range(5):
        candidate_id = session.scalar(
            select(SubmissionRow.id)
            .where(SubmissionRow.status == "queued")
            .order_by(SubmissionRow.created_at)
            .limit(1)
        )
        if candidate_id is None:
            return None
        res = session.execute(
            update(SubmissionRow)
            .where(SubmissionRow.id == candidate_id, SubmissionRow.status == "queued")
            .values(
                status="running",
                worker_id=worker_id,
                started_at=utcnow(),
                lease_expires_at=lease_deadline(),
            )
        )
        session.commit()
        if getattr(res, "rowcount", 0) == 1:
            return session.get(SubmissionRow, candidate_id)
    return None
