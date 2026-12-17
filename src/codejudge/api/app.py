"""REST API.

The API validates and enqueues; it never runs candidate code. Workers
(``codejudge worker``) execute submissions inside the sandbox.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select

from codejudge import __version__
from codejudge.api import github as gh
from codejudge.benchmark import RunUpload, build_leaderboard, save_uploaded_run
from codejudge.config import get_settings
from codejudge.db import SubmissionRow, TaskRow, session_scope
from codejudge.models import EvaluationReport, SubmissionRequest, Task
from codejudge.report import redact_hidden, render_markdown

log = logging.getLogger(__name__)

app = FastAPI(
    title="CodeJudge",
    version=__version__,
    description="Evaluate AI-generated code with independent, sandboxed verification stages.",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
    """If CODEJUDGE_API_TOKEN is set, mutating endpoints need that token or an owner key."""
    token = get_settings().api_token
    if not token or authorization == f"Bearer {token}":
        return
    from codejudge.tenancy import resolve_owner

    if resolve_owner(authorization):
        return
    raise HTTPException(status_code=401, detail="invalid or missing bearer token")


def is_privileged(authorization: str | None) -> bool:
    """A bearer matching the configured token may see hidden material.

    An empty token is not privileged. ``CODEJUDGE_ALLOW_OPEN_ACCESS=1`` restores
    the open demo behavior, and only when no token is configured.
    """
    settings = get_settings()
    token = settings.api_token
    if token:
        return authorization == f"Bearer {token}"
    return settings.allow_open_access


Auth = Depends(require_token)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class SubmissionCreated(BaseModel):
    id: str
    status: str
    task_id: str


class SubmissionSummary(BaseModel):
    id: str
    task_id: str
    status: str
    source: str
    candidates: list[str]
    ranking: list[str] | None = None
    created_at: str
    finished_at: str | None = None


class SubmissionDetail(SubmissionSummary):
    error: str | None = None
    report: EvaluationReport | None = None


def _summary(row: SubmissionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "status": row.status,
        "source": row.source,
        "candidates": [c["label"] for c in row.request.get("candidates", [])],
        "ranking": (row.report or {}).get("ranking"),
        "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, str]:
    s = get_settings()
    return {"status": "ok", "version": __version__, "sandbox": s.sandbox_backend}


@app.put("/api/tasks/{task_id}", dependencies=[Auth])
def upsert_task(
    task_id: str,
    task: Task,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    if task.id != task_id:
        raise HTTPException(400, "task id in path and body differ")
    from codejudge.tenancy import resolve_owner

    owner = None if is_privileged(authorization) else resolve_owner(authorization)
    with session_scope() as s:
        row = s.get(TaskRow, task_id)
        spec = task.model_dump(mode="json")
        if row is None:
            s.add(TaskRow(id=task_id, title=task.title, spec=spec, owner_id=owner))
        elif row.owner_id not in {None, owner} and not is_privileged(authorization):
            raise HTTPException(404, "task not found")
        else:
            row.title, row.spec = task.title, spec
            if owner:
                row.owner_id = owner
    return {"id": task_id, "title": task.title}


@app.get("/api/tasks")
def list_tasks() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(TaskRow).order_by(TaskRow.id)).all()
        return [
            {
                "id": r.id,
                "title": r.title,
                "language": r.spec.get("language") or "python",
                "module": r.spec.get("module") or "solution",
                "visible_tests": sum(not t["hidden"] for t in r.spec.get("tests", [])),
                "hidden_tests": sum(t["hidden"] for t in r.spec.get("tests", [])),
                "benchmarks": len(r.spec.get("benchmarks", [])),
            }
            for r in rows
        ]


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str, authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    with session_scope() as s:
        row = s.get(TaskRow, task_id)
        if row is None:
            raise HTTPException(404, "task not found")
        task = Task.model_validate(row.spec)
        owner_id = row.owner_id
    return (
        task.model_dump(mode="json")
        if _sees_hidden(authorization, owner_id)
        else task.public_view()
    )


def _sees_hidden(authorization: str | None, owner_id: str | None) -> bool:
    if is_privileged(authorization):
        return True
    from codejudge.tenancy import resolve_owner

    actor = resolve_owner(authorization)
    return bool(actor and owner_id and actor == owner_id)


def _can_read_submission(authorization: str | None, owner_id: str | None) -> bool:
    if is_privileged(authorization):
        return True
    from codejudge.tenancy import resolve_owner

    actor = resolve_owner(authorization)
    if actor:
        return actor == owner_id
    return owner_id is None


def _enqueue(
    req: SubmissionRequest,
    *,
    source: str = "api",
    github: dict[str, Any] | None = None,
    owner_id: str | None = None,
) -> SubmissionCreated:
    settings = get_settings()
    if len(req.candidates) > settings.max_candidates:
        raise HTTPException(413, f"at most {settings.max_candidates} candidates per submission")
    with session_scope() as s:
        if req.task is not None:
            task = req.task
        else:
            row = s.get(TaskRow, req.task_id)
            if row is None:
                raise HTTPException(404, f"task {req.task_id!r} not found")
            task = Task.model_validate(row.spec)
        if req.stages:
            from codejudge.stages import STAGE_ORDER

            unknown = set(req.stages) - set(STAGE_ORDER)
            if unknown:
                raise HTTPException(422, f"unknown stage(s): {sorted(unknown)}")
        sub = SubmissionRow(
            task_id=task.id,
            source=source,
            task_spec=task.model_dump(mode="json"),
            request={
                "candidates": [c.model_dump(mode="json") for c in req.candidates],
                "stages": req.stages,
            },
            github=github,
            owner_id=owner_id,
        )
        s.add(sub)
        s.flush()
        created = SubmissionCreated(id=sub.id, status=sub.status, task_id=task.id)
    return created


def _maybe_inline(background: BackgroundTasks) -> None:
    """Demo mode only: let this process also act as a worker."""
    if get_settings().inline_worker:
        background.add_task(_inline_drain)


_inline_lock = threading.Lock()


def _inline_drain() -> None:
    from codejudge.worker import run_once

    with _inline_lock:
        run_once()


@app.post("/api/submissions", status_code=202, dependencies=[Auth])
def create_submission(
    req: SubmissionRequest,
    background: BackgroundTasks,
    authorization: Annotated[str | None, Header()] = None,
) -> SubmissionCreated:
    from codejudge.tenancy import resolve_owner

    owner = None if is_privileged(authorization) else resolve_owner(authorization)
    created = _enqueue(req, owner_id=owner)
    _maybe_inline(background)
    return created


@app.get("/api/submissions")
def list_submissions(
    task_id: str | None = None,
    limit: Annotated[int, Query(le=200)] = 50,
    authorization: Annotated[str | None, Header()] = None,
) -> list[SubmissionSummary]:
    from codejudge.tenancy import resolve_owner

    with session_scope() as s:
        q = select(SubmissionRow).order_by(SubmissionRow.created_at.desc()).limit(limit)
        if task_id:
            q = q.where(SubmissionRow.task_id == task_id)
        if not is_privileged(authorization):
            actor = resolve_owner(authorization)
            if actor:
                q = q.where(SubmissionRow.owner_id == actor)
            else:
                q = q.where(SubmissionRow.owner_id.is_(None))
        return [SubmissionSummary(**_summary(r)) for r in s.scalars(q).all()]


def _load_report(
    submission_id: str, authorization: str | None, view: str
) -> tuple[SubmissionRow, EvaluationReport | None]:
    with session_scope() as s:
        row = s.get(SubmissionRow, submission_id)
        if row is None or not _can_read_submission(authorization, row.owner_id):
            raise HTTPException(404, "submission not found")
        owner_id = row.owner_id
    report = EvaluationReport.model_validate(row.report) if row.report else None
    if report is not None and (view == "public" or not _sees_hidden(authorization, owner_id)):
        report = redact_hidden(report)
    return row, report


@app.get("/api/submissions/{submission_id}")
def get_submission(
    submission_id: str,
    view: Annotated[str, Query(pattern="^(full|public)$")] = "full",
    authorization: Annotated[str | None, Header()] = None,
) -> SubmissionDetail:
    row, report = _load_report(submission_id, authorization, view)
    return SubmissionDetail(**_summary(row), error=row.error, report=report)


@app.get("/api/submissions/{submission_id}/report.md", response_class=PlainTextResponse)
def get_report_markdown(
    submission_id: str,
    view: Annotated[str, Query(pattern="^(full|public)$")] = "full",
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    row, report = _load_report(submission_id, authorization, view)
    if report is None:
        raise HTTPException(409, f"submission is {row.status}")
    return render_markdown(report)


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------


@app.post("/api/github/evaluate", status_code=202, dependencies=[Auth])
def github_evaluate(
    req: gh.GitHubEvaluateRequest, background: BackgroundTasks
) -> SubmissionCreated:
    with gh._client() as client:
        try:
            if req.candidates is None or req.task_id is None:
                cfg = gh.load_repo_config(client, req.repo, req.ref)
                task_id = req.task_id or cfg.task_id
                specs = req.candidates or cfg.candidates
            else:
                task_id, specs = req.task_id, req.candidates
            candidates = gh.candidates_from_repo(client, req.repo, req.ref, specs)
        except Exception as exc:
            raise HTTPException(502, f"could not read repository: {exc}") from exc
    created = _enqueue(
        SubmissionRequest(task_id=task_id, candidates=candidates),
        source="github",
        github={"repo": req.repo, "sha": req.ref, "pr_number": None},
    )
    _maybe_inline(background)
    return created


@app.post("/api/github/webhook", status_code=202)
async def github_webhook(
    request: Request,
    background: BackgroundTasks,
    x_github_event: Annotated[str | None, Header()] = None,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    secret = get_settings().github_webhook_secret
    body = await request.body()
    if not secret:
        raise HTTPException(503, "webhook secret not configured")
    if not gh.verify_signature(secret, body, x_hub_signature_256):
        raise HTTPException(401, "bad signature")
    if x_github_event == "ping":
        return {"ok": True}
    if x_github_event != "pull_request":
        return {"ignored": x_github_event}
    event = json.loads(body)
    if event.get("action") not in {"opened", "synchronize", "reopened"}:
        return {"ignored": event.get("action")}
    pr = event["pull_request"]
    repo = pr["head"]["repo"]["full_name"]
    sha = pr["head"]["sha"]
    with gh._client() as client:
        try:
            cfg = gh.load_repo_config(client, repo, sha)
            candidates = gh.candidates_from_repo(client, repo, sha, cfg.candidates)
        except gh.RepoConfigError as exc:
            status_repo = event["repository"]["full_name"]
            if exc.kind == "absent":
                state, description = "success", "codejudge not configured"
            else:
                state, description = "failure", "codejudge config invalid"
            try:
                gh.post_commit_status(status_repo, sha, state, description)
            except Exception:
                log.exception("failed to post config status for %s@%s", status_repo, sha)
            return {"status": exc.kind}
        except Exception as exc:
            return {"ignored": f"no usable {gh.CONFIG_FILE}: {exc}"}
    created = _enqueue(
        SubmissionRequest(task_id=cfg.task_id, candidates=candidates, stages=cfg.stages),
        source="github",
        github={
            "repo": event["repository"]["full_name"],
            "sha": sha,
            "pr_number": pr["number"],
            "fail_under": cfg.fail_under,
            "checks": cfg.checks,
        },
    )
    _maybe_inline(background)
    return created.model_dump()


# ---------------------------------------------------------------------------
# Leaderboard. Reads stored runs. Does not evaluate or rescore them.
# ---------------------------------------------------------------------------


def _runs_root() -> Path | None:
    raw = get_settings().runs_dir
    return Path(raw) if raw else None


@app.get("/api/runs")
def list_runs() -> dict[str, Any]:
    root = _runs_root()
    if root is None or not root.is_dir():
        return {"configured": root is not None, "runs": []}
    names = sorted(p.name for p in root.iterdir() if (p / "manifest.json").is_file())
    return {"configured": True, "runs": names}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    root = _runs_root()
    if root is None:
        raise HTTPException(404, "CODEJUDGE_RUNS_DIR is not set")
    try:
        path = (root / run_id).resolve()
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(422, "run id escapes the runs directory") from exc
    if not path.is_dir() or not (path / "manifest.json").is_file():
        raise HTTPException(404, "run not found")
    try:
        board = build_leaderboard(path)
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, f"run cannot be read: {exc}") from exc
    return board.model_dump(mode="json")


@app.post("/api/runs/{run_id}", status_code=201, dependencies=[Auth])
def upload_run(run_id: str, body: RunUpload) -> dict[str, str]:
    root = _runs_root()
    if root is None:
        raise HTTPException(404, "CODEJUDGE_RUNS_DIR is not set")
    root.mkdir(parents=True, exist_ok=True)
    try:
        save_uploaded_run(root, run_id, body)
    except FileExistsError as exc:
        raise HTTPException(409, f"run {run_id!r} already exists") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": run_id}


class RetentionBody(BaseModel):
    retain_days: int = Field(ge=1, le=3650)
    keep_scorecard: bool = True


@app.post("/api/owners/{owner_id}/keys", dependencies=[Auth])
def create_owner_key(
    owner_id: str, authorization: Annotated[str | None, Header()] = None
) -> dict[str, str]:
    if not is_privileged(authorization):
        raise HTTPException(403, "only the operator token can issue owner keys")
    from codejudge.tenancy import issue_api_key

    with session_scope() as s:
        try:
            token = issue_api_key(s, owner_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return {"token": token}


@app.put("/api/owners/{owner_id}/retention", dependencies=[Auth])
def put_retention(
    owner_id: str,
    body: RetentionBody,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, int | bool]:
    from codejudge.tenancy import resolve_owner, set_retention

    if not is_privileged(authorization) and resolve_owner(authorization) != owner_id:
        raise HTTPException(403, "retention can be set by the operator or that owner")
    with session_scope() as s:
        try:
            set_retention(
                s, owner_id, retain_days=body.retain_days, keep_scorecard=body.keep_scorecard
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return {"retain_days": body.retain_days, "keep_scorecard": body.keep_scorecard}


@app.post("/api/retention/sweep", dependencies=[Auth])
def sweep_retention(authorization: Annotated[str | None, Header()] = None) -> dict[str, int]:
    if not is_privileged(authorization):
        raise HTTPException(403, "only the operator token can sweep retention")
    from codejudge.tenancy import apply_retention

    with session_scope() as s:
        changed = apply_retention(s)
    return {"updated": changed}


@app.post("/api/runs/{run_id}/archive", status_code=201, dependencies=[Auth])
async def upload_archive(run_id: str, request: Request) -> dict[str, str]:
    from codejudge.artifacts import ArtifactError, ingest_zip

    root = _runs_root()
    if root is None:
        raise HTTPException(404, "CODEJUDGE_RUNS_DIR is not set")
    root.mkdir(parents=True, exist_ok=True)
    try:
        ingest_zip(root, run_id, await request.body())
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, f"run {run_id!r} already exists") from exc
    return {"id": run_id}


@app.get("/api/runs/{left_id}/compare/{right_id}")
def compare_stored_runs(left_id: str, right_id: str) -> dict[str, Any]:
    from codejudge.artifacts import compare_runs

    root = _runs_root()
    if root is None:
        raise HTTPException(404, "CODEJUDGE_RUNS_DIR is not set")
    try:
        return compare_runs(root, left_id, right_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


# Serve the built dashboard, if present (frontend/dist).
_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="ui")
