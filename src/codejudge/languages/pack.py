"""Language packs. One pipeline calls these; it does not grow a second evaluator."""

from __future__ import annotations

from dataclasses import dataclass

from codejudge.languages.common import (
    ParsedDiagnostic,
    build_result,
    candidate_test_result,
    findings_from,
    logs_of,
    task_test_result,
    tool_missing,
    toolchain_error,
)
from codejudge.languages.parsers import (
    parse_cj_json_tests,
    parse_gcc,
    parse_go_build,
    parse_go_test_json,
    parse_javac,
    parse_node_syntax,
    parse_tsc,
)
from codejudge.languages.security_scan import penalty, scan_source
from codejudge.models import Finding, Severity, StageResult, StageStatus
from codejudge.stages.base import StageContext

# Runs the task's own test modules. Each module exports ``tests``: [name, fn].
_NODE_HARNESS = r"""
const fs = require('fs');
const path = require('path');
const files = JSON.parse(process.argv[2]);
const results = [];
for (const file of files) {
  let mod;
  try {
    mod = require(path.resolve(file));
  } catch (err) {
    results.push({nodeid: file + '::collect', outcome: 'failed', message: String(err && err.message || err)});
    continue;
  }
  const tests = mod.tests || [];
  for (const entry of tests) {
    const name = entry[0];
    const fn = entry[1];
    const nodeid = file.replace(/\\/g, '/') + '::' + name;
    try {
      fn();
      results.push({nodeid, outcome: 'passed'});
    } catch (err) {
      results.push({nodeid, outcome: 'failed', message: String(err && err.message || err)});
    }
  }
}
process.stdout.write(JSON.stringify({tests: results}));
"""


@dataclass(frozen=True)
class LanguagePack:
    """Commands and parsers for one language. Execution still goes through Sandbox.run."""

    name: str
    test_extension: str
    source_extension: str
    build_tool: str

    def module_file(self, ctx: StageContext) -> str:
        return f"{ctx.task.module}{self.source_extension}"

    def build_argv(self, ctx: StageContext) -> list[str]:
        raise NotImplementedError

    def test_argv(self, paths: list[str]) -> list[str]:
        raise NotImplementedError

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        raise NotImplementedError

    def parse_tests(self, text: str, paths: list[str] | None = None) -> list | None:
        return parse_cj_json_tests(text)

    def build(self, ctx: StageContext) -> StageResult:
        module_file = self.module_file(ctx)
        if module_file not in ctx.candidate.files:
            return StageResult(
                stage="build",
                status=StageStatus.failed,
                score=0,
                summary=f"missing required module file '{module_file}'",
            )
        res = ctx.run(self.build_argv(ctx), timeout=min(ctx.task.limits.timeout_seconds, 60))
        if tool_missing(res):
            return toolchain_error("build", self.build_tool, res)
        text = f"{res.stdout}\n{res.stderr}"
        diagnostics = self.parse_build(text)
        if res.timed_out:
            diagnostics = [
                ParsedDiagnostic(
                    module_file, None, "build timed out", "timeout", tool=self.build_tool
                )
            ]
        elif not diagnostics and not res.ok:
            diagnostics = [
                ParsedDiagnostic(
                    module_file,
                    None,
                    res.describe_failure(),
                    "build",
                    tool=self.build_tool,
                )
            ]
        return build_result("build", diagnostics, ok_summary="compiled cleanly")

    def run_task_tests(self, ctx: StageContext, hidden: bool) -> StageResult:
        stage = "hidden_tests" if hidden else "visible_tests"
        suites = [suite for suite in ctx.task.tests if suite.hidden == hidden]
        if not suites:
            return StageResult(
                stage=stage, status=StageStatus.skipped, summary="task defines no such tests"
            )
        paths = [f"_cj_tests/{suite.name}{self.test_extension}" for suite in suites]
        res = ctx.run(self.test_argv(paths), timeout=ctx.task.limits.timeout_seconds)
        if tool_missing(res):
            return toolchain_error(stage, self.build_tool, res)
        if res.timed_out or res.oom_killed:
            return task_test_result(
                ctx,
                stage=stage,
                hidden=hidden,
                parsed=None,
                logs=logs_of(res),
                aborted=res.describe_failure(),
            )
        parsed = self.parse_tests(f"{res.stdout}\n{res.stderr}", paths)
        if parsed is None:
            return task_test_result(
                ctx,
                stage=stage,
                hidden=hidden,
                parsed=None,
                logs=logs_of(res),
                aborted="test runner produced no results",
            )
        return task_test_result(ctx, stage=stage, hidden=hidden, parsed=parsed, logs=logs_of(res))

    def run_candidate_tests(self, ctx: StageContext) -> StageResult:
        paths = ctx.candidate_test_paths
        if not paths:
            return StageResult(
                stage="candidate_tests",
                status=StageStatus.skipped,
                summary="candidate submitted no tests",
            )
        res = ctx.run(self.test_argv(paths), timeout=ctx.task.limits.timeout_seconds)
        if tool_missing(res):
            return toolchain_error("candidate_tests", self.build_tool, res)
        parsed = None if res.timed_out else self.parse_tests(f"{res.stdout}\n{res.stderr}", paths)
        return candidate_test_result("candidate_tests", parsed, logs_of(res))

    def static_analysis(self, ctx: StageContext) -> StageResult:
        """Compiler warnings are the static signal when a language has no separate linter."""
        res = ctx.run(self.build_argv(ctx), timeout=60)
        if tool_missing(res):
            return toolchain_error("static_analysis", self.build_tool, res)
        diagnostics = [
            item
            for item in self.parse_build(f"{res.stdout}\n{res.stderr}")
            if item.rule == "warning"
        ]
        findings = findings_from(diagnostics)
        if findings:
            return StageResult(
                stage="static_analysis",
                status=StageStatus.warning,
                score=max(0, 100 - 5 * len(findings)),
                summary=f"{len(findings)} compiler warning(s)",
                findings=findings,
                logs=logs_of(res),
            )
        return StageResult(
            stage="static_analysis",
            status=StageStatus.passed,
            score=100,
            summary="no compiler warnings",
            logs=logs_of(res),
        )

    def security(self, ctx: StageContext) -> StageResult:
        diagnostics = []
        for path, source in ctx.candidate.solution_files().items():
            diagnostics.extend(scan_source(self.name, path, source))
        findings = findings_from(diagnostics)
        lost = penalty(diagnostics)
        if any(item.severity == Severity.critical for item in diagnostics):
            status = StageStatus.failed
        elif findings:
            status = StageStatus.warning
        else:
            status = StageStatus.passed
        return StageResult(
            stage="security",
            status=status,
            score=max(0, 100 - lost),
            summary="no textual security findings" if not findings else findings[0].message,
            findings=findings,
            metrics={"scanner": "codejudge-scan", "penalty": lost},
        )

    def inspect(self, path: str, source: str) -> list[Finding]:
        """Host-side textual integrity scan. It does not execute the file."""
        findings: list[Finding] = []
        markers = ("_cj_", "CJ_OUT", "_cj_tests")
        for marker in markers:
            if marker in source:
                line = source.split(marker, 1)[0].count("\n") + 1
                findings.append(
                    Finding(
                        tool="integrity",
                        rule="harness-probe",
                        message=f"references the harness marker {marker}",
                        severity=Severity.critical,
                        file=path,
                        line=line,
                    )
                )
        return findings


class JavaScriptPack(LanguagePack):
    def __init__(self) -> None:
        super().__init__("javascript", ".js", ".js", "node")

    def build_argv(self, ctx: StageContext) -> list[str]:
        return ["node", "--check", self.module_file(ctx)]

    def test_argv(self, paths: list[str]) -> list[str]:
        import json

        return ["node", "-e", _NODE_HARNESS, json.dumps(paths)]

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        return parse_node_syntax(text)


class TypeScriptPack(LanguagePack):
    def __init__(self) -> None:
        super().__init__("typescript", ".ts", ".ts", "tsc")

    def build_argv(self, ctx: StageContext) -> list[str]:
        return [
            "tsc",
            "--pretty",
            "false",
            "--noEmit",
            "--strict",
            "--target",
            "ES2022",
            "--module",
            "commonjs",
            self.module_file(ctx),
        ]

    def test_argv(self, paths: list[str]) -> list[str]:
        import json

        return ["node", "--experimental-strip-types", "-e", _NODE_HARNESS, json.dumps(paths)]

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        typed = parse_tsc(text)
        return typed or parse_node_syntax(text)


class JavaPack(LanguagePack):
    def __init__(self) -> None:
        super().__init__("java", ".java", ".java", "javac")

    def build_argv(self, ctx: StageContext) -> list[str]:
        sources = [path for path in ctx.solution_paths if path.endswith(".java")]
        return ["javac", "-encoding", "UTF-8", "-Xlint:all", *sources]

    def test_argv(self, paths: list[str]) -> list[str]:
        # Each test class has a main that prints a JSON line. Compile then run them.
        classes = [path.rsplit("/", 1)[-1].removesuffix(".java") for path in paths]
        script = (
            "javac -encoding UTF-8 -d . "
            + " ".join(paths)
            + " && "
            + " && ".join(f"java {name}" for name in classes)
        )
        return ["sh", "-c", script]

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        return parse_javac(text)

    def parse_tests(self, text: str, paths: list[str] | None = None):
        collected = []
        for line in text.splitlines():
            parsed = parse_cj_json_tests(line)
            if parsed:
                collected.extend(parsed)
        return collected or parse_cj_json_tests(text)


class GoPack(LanguagePack):
    def __init__(self) -> None:
        super().__init__("go", "_test.go", ".go", "go")

    def build_argv(self, ctx: StageContext) -> list[str]:
        return ["go", "test", "-c", "-o", "/dev/null", "."]

    def test_argv(self, paths: list[str]) -> list[str]:
        return ["go", "test", "-json", "."]

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        return parse_go_build(text)

    def parse_tests(self, text: str, paths: list[str] | None = None):
        items = parse_go_test_json(text)
        if not paths or len(paths) != 1:
            return items
        suite = paths[0].rsplit("/", 1)[-1].removesuffix("_test.go")
        return [
            type(item)(f"{suite}::{item.nodeid}", item.outcome, item.duration_ms, item.message)
            for item in items
        ]


class CppPack(LanguagePack):
    def __init__(self) -> None:
        super().__init__("cpp", ".cpp", ".cpp", "g++")

    def build_argv(self, ctx: StageContext) -> list[str]:
        sources = [path for path in ctx.solution_paths if path.endswith((".cpp", ".cc", ".cxx"))]
        return ["g++", "-std=c++20", "-Wall", "-Wextra", "-fsyntax-only", *sources]

    def test_argv(self, paths: list[str]) -> list[str]:
        sources = " ".join(paths)
        # The test translation unit defines main and prints one JSON object.
        return ["sh", "-c", f"g++ -std=c++20 -Wall -Wextra -o /tmp/cjtest {sources} && /tmp/cjtest"]

    def parse_build(self, text: str) -> list[ParsedDiagnostic]:
        return parse_gcc(text)


_PACKS = {
    "javascript": JavaScriptPack(),
    "typescript": TypeScriptPack(),
    "java": JavaPack(),
    "go": GoPack(),
    "cpp": CppPack(),
}


def pack_for(language: str) -> LanguagePack:
    try:
        return _PACKS[language]
    except KeyError as exc:
        raise ValueError(f"no language pack for {language!r}") from exc


def test_suffix(language: str) -> str:
    if language == "python":
        return ".py"
    return pack_for(language).test_extension
