"""Shared stage results for language packs.

Python stages keep their own pytest path. Every other pack turns a tool's
stdout into the same ``StageResult`` shape, so scoring never grows a
per-language formula.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from codejudge.models import (
    Finding,
    Severity,
    StageResult,
    StageStatus,
    TestCaseResult,
    TestCategory,
)
from codejudge.sandbox.base import ExecResult
from codejudge.stages.base import StageContext

_MISSING = re.compile(
    r"not found|not recognized|no such file or directory|cannot find the file",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedTest:
    nodeid: str
    outcome: str
    duration_ms: float = 0.0
    message: str | None = None


@dataclass(frozen=True)
class ParsedDiagnostic:
    file: str | None
    line: int | None
    message: str
    rule: str
    severity: Severity = Severity.high
    tool: str = "compiler"


def tool_missing(res: ExecResult) -> bool:
    """The sandbox could not start the compiler or runtime."""
    if res.exit_code == 127:
        return True
    return _MISSING.search(f"{res.stderr}\n{res.stdout}") is not None


def toolchain_error(stage: str, tool: str, res: ExecResult) -> StageResult:
    detail = (res.stderr or res.stdout or res.describe_failure()).strip().splitlines()
    summary = detail[0][:300] if detail else res.describe_failure()
    return StageResult(
        stage=stage,
        status=StageStatus.error,
        summary=f"{tool} is not available: {summary}",
        logs=(res.stderr or res.stdout)[-4000:],
    )


def findings_from(diagnostics: list[ParsedDiagnostic]) -> list[Finding]:
    return [
        Finding(
            tool=item.tool,
            rule=item.rule,
            message=item.message,
            severity=item.severity,
            file=item.file,
            line=item.line,
        )
        for item in diagnostics
    ]


def build_result(
    stage: str, diagnostics: list[ParsedDiagnostic], *, ok_summary: str
) -> StageResult:
    findings = findings_from(diagnostics)
    ok = not findings
    return StageResult(
        stage=stage,
        status=StageStatus.passed if ok else StageStatus.failed,
        score=100 if ok else 0,
        summary=ok_summary if ok else findings[0].message,
        findings=findings,
    )


def _suite_name(nodeid: str) -> str:
    head = nodeid.split("::", 1)[0]
    leaf = head.rsplit("/", 1)[-1]
    return leaf.rsplit(".", 1)[0]


def task_test_result(
    ctx: StageContext,
    *,
    stage: str,
    hidden: bool,
    parsed: list[ParsedTest] | None,
    logs: str,
    aborted: str | None = None,
) -> StageResult:
    """Map parsed tests onto the task's suites. Unknown node ids are dropped."""
    suites = [suite for suite in ctx.task.tests if suite.hidden == hidden]
    meta = {suite.name: suite for suite in suites}
    if aborted is not None or parsed is None:
        return StageResult(
            stage=stage,
            status=StageStatus.failed,
            score=0,
            summary=f"test run aborted: {aborted or 'no results'}",
            metrics={"passed": 0, "total": None},
            logs="" if hidden else logs,
        )
    tests: list[TestCaseResult] = []
    for item in parsed:
        suite = meta.get(_suite_name(item.nodeid))
        if suite is None:
            continue
        tests.append(
            TestCaseResult(
                nodeid=item.nodeid,
                suite=suite.name,
                category=suite.category,
                hidden=suite.hidden,
                outcome=item.outcome,
                duration_ms=item.duration_ms,
                message=item.message,
            )
        )
    counted = [item for item in tests if item.outcome != "skipped"]
    passed = sum(item.outcome == "passed" for item in counted)
    total = len(counted)
    rate = 100.0 * passed / total if total else 0.0
    by_cat: dict[str, dict[str, int]] = {}
    for cat in TestCategory:
        group = [item for item in counted if item.category == cat]
        if group:
            by_cat[cat.value] = {
                "passed": sum(item.outcome == "passed" for item in group),
                "total": len(group),
            }
    if total and passed == total:
        status = StageStatus.passed
    elif rate >= 50:
        status = StageStatus.warning
    else:
        status = StageStatus.failed
    return StageResult(
        stage=stage,
        status=status,
        score=round(rate, 2),
        summary=f"{passed}/{total} tests passed",
        metrics={"passed": passed, "total": total, "by_category": by_cat},
        tests=tests,
        logs="" if hidden else logs,
    )


def candidate_test_result(
    stage: str, parsed: list[ParsedTest] | None, logs: str, *, coverage: float | None = None
) -> StageResult:
    if parsed is None:
        return StageResult(
            stage=stage, status=StageStatus.failed, score=0, summary="test run aborted", logs=logs
        )
    tests = [
        TestCaseResult(
            nodeid=item.nodeid,
            suite=_suite_name(item.nodeid),
            category=TestCategory.correctness,
            hidden=False,
            outcome=item.outcome,
            duration_ms=item.duration_ms,
            message=item.message,
        )
        for item in parsed
    ]
    passed = sum(item.outcome == "passed" for item in tests)
    total = sum(item.outcome != "skipped" for item in tests)
    cov = float(coverage or 0.0)
    if total == 0 or passed < total / 2:
        status = StageStatus.failed
    elif passed == total and cov >= 80:
        status = StageStatus.passed
    else:
        status = StageStatus.warning
    return StageResult(
        stage=stage,
        status=status,
        score=round(cov * (passed / total if total else 0), 2),
        summary=f"{passed}/{total} own tests passed, {cov:.1f}% line coverage",
        metrics={"passed": passed, "total": total, "coverage_percent": round(cov, 2)},
        tests=tests,
        logs=logs,
    )


def last_json(stdout: str) -> dict[str, object] | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def logs_of(res: ExecResult) -> str:
    return f"{res.stdout[-4000:]}\n{res.stderr[-4000:]}".strip()
