"""GitHub Check Runs as a second transport for the same verdict.

Commit status from D10 stays. A check run can be required in branch protection
and can annotate a line. It does not compute a new score.
"""

from __future__ import annotations

from typing import Any

from codejudge.api.github import _client, commit_state
from codejudge.models import EvaluationReport
from codejudge.report import redact_hidden


def annotations_for(report: EvaluationReport, *, limit: int = 50) -> list[dict[str, Any]]:
    """Line annotations from public findings. Hidden-stage text is already redacted."""
    notes: list[dict[str, Any]] = []
    for candidate in report.candidates:
        for stage in candidate.stages:
            for finding in stage.findings:
                if not finding.file or not finding.line or finding.line < 1:
                    continue
                notes.append(
                    {
                        "path": finding.file,
                        "start_line": finding.line,
                        "end_line": finding.line,
                        "annotation_level": (
                            "failure"
                            if finding.severity.value in {"high", "critical"}
                            else "warning"
                        ),
                        "message": f"{candidate.label}: {finding.message}"[:600],
                        "title": finding.rule[:80],
                    }
                )
                if len(notes) >= limit:
                    return notes
    return notes


def check_conclusion(verdict: str, overall: float | None, fail_under: float | None) -> str:
    """Check-run conclusion. ``success`` and ``failure`` match the commit status."""
    return "success" if commit_state(verdict, overall, fail_under) == "success" else "failure"


def create_check_run(repo: str, sha: str, *, name: str = "codejudge") -> int:
    with _client() as client:
        response = client.post(
            f"/repos/{repo}/check-runs",
            json={"name": name, "head_sha": sha, "status": "in_progress"},
        )
        response.raise_for_status()
        data = response.json()
    run_id = data.get("id")
    if not isinstance(run_id, int):
        raise RuntimeError("GitHub did not return a check run id")
    return run_id


def complete_check_run(
    repo: str,
    check_run_id: int,
    report_json: dict[str, Any],
    *,
    fail_under: float | None,
) -> None:
    report = redact_hidden(EvaluationReport.model_validate(report_json))
    best = next(c for c in report.candidates if c.label == report.ranking[0])
    conclusion = check_conclusion(best.verdict.value, best.scorecard.overall, fail_under)
    summary = f"best: {best.label} ({best.verdict.value})"
    with _client() as client:
        response = client.patch(
            f"/repos/{repo}/check-runs/{check_run_id}",
            json={
                "status": "completed",
                "conclusion": conclusion,
                "output": {
                    "title": summary[:140],
                    "summary": summary,
                    "annotations": annotations_for(report),
                },
            },
        )
        response.raise_for_status()
