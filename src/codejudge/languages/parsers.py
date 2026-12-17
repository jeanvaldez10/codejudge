"""Turn compiler and test-runner text into diagnostics and test records.

These parsers are pure. A missing toolchain is detected by the caller from
the process result; a parser never treats unreadable output as a clean pass.
"""

from __future__ import annotations

import json
import re

from codejudge.languages.common import ParsedDiagnostic, ParsedTest
from codejudge.models import Severity

_JAVAC = re.compile(
    r"^(?P<file>[^:\n]+):(?P<line>\d+): (?P<kind>error|warning): (?P<msg>.+)$",
    re.MULTILINE,
)
_TSC = re.compile(
    r"^(?P<file>[^(\n]+)\((?P<line>\d+),\d+\): (?P<kind>error|warning) (?P<code>TS\d+): (?P<msg>.+)$",
    re.MULTILINE,
)
_GCC = re.compile(
    r"^(?P<file>[^:\n]+):(?P<line>\d+):\d+: (?P<kind>error|warning|fatal error): (?P<msg>.+)$",
    re.MULTILINE,
)
_GO = re.compile(r"^(?P<file>[^:\n]+\.go):(?P<line>\d+):\d+: (?P<msg>.+)$", re.MULTILINE)
_NODE = re.compile(
    r"^(?P<msg>SyntaxError: .+)\n(?:.*\n)*?(?P<file>[^\s:(]+\.(?:js|mjs|cjs|ts|tsx)):(?P<line>\d+)",
    re.MULTILINE,
)


def _kind(kind: str) -> Severity:
    return Severity.medium if kind == "warning" else Severity.high


def parse_javac(text: str) -> list[ParsedDiagnostic]:
    return [
        ParsedDiagnostic(
            file=m.group("file"),
            line=int(m.group("line")),
            message=m.group("msg").strip(),
            rule=m.group("kind"),
            severity=_kind(m.group("kind")),
            tool="javac",
        )
        for m in _JAVAC.finditer(text)
    ]


def parse_tsc(text: str) -> list[ParsedDiagnostic]:
    return [
        ParsedDiagnostic(
            file=m.group("file").strip(),
            line=int(m.group("line")),
            message=m.group("msg").strip(),
            rule=m.group("code"),
            severity=_kind(m.group("kind")),
            tool="tsc",
        )
        for m in _TSC.finditer(text)
    ]


def parse_gcc(text: str) -> list[ParsedDiagnostic]:
    found: list[ParsedDiagnostic] = []
    for m in _GCC.finditer(text):
        kind = "error" if "error" in m.group("kind") else "warning"
        found.append(
            ParsedDiagnostic(
                file=m.group("file"),
                line=int(m.group("line")),
                message=m.group("msg").strip(),
                rule=kind,
                severity=_kind(kind),
                tool="g++",
            )
        )
    return found


def parse_go_build(text: str) -> list[ParsedDiagnostic]:
    return [
        ParsedDiagnostic(
            file=m.group("file"),
            line=int(m.group("line")),
            message=m.group("msg").strip(),
            rule="compile",
            tool="go",
        )
        for m in _GO.finditer(text)
    ]


def parse_node_syntax(text: str) -> list[ParsedDiagnostic]:
    match = _NODE.search(text)
    if match:
        return [
            ParsedDiagnostic(
                file=match.group("file"),
                line=int(match.group("line")),
                message=match.group("msg").strip(),
                rule="syntax",
                tool="node",
            )
        ]
    if "SyntaxError" in text:
        line = next((ln.strip() for ln in text.splitlines() if "SyntaxError" in ln), "SyntaxError")
        return [ParsedDiagnostic(file=None, line=None, message=line, rule="syntax", tool="node")]
    return []


def parse_tap(text: str) -> list[ParsedTest]:
    """Parse a TAP stream. YAML blocks supply the failure message."""
    tests: list[ParsedTest] = []
    pending_message: list[str] = []
    in_yaml = False
    for raw in text.splitlines():
        line = raw.rstrip()
        marker = line.strip()
        if marker == "---":
            in_yaml = True
            pending_message = []
            continue
        if marker == "..." and in_yaml:
            in_yaml = False
            if tests and pending_message:
                message = " ".join(pending_message).strip() or None
                last = tests[-1]
                tests[-1] = ParsedTest(last.nodeid, last.outcome, last.duration_ms, message)
                pending_message = []
            continue
        if in_yaml:
            if ":" in line:
                key, _, value = line.strip().partition(":")
                if key in {"message", "error"} and value.strip():
                    pending_message.append(value.strip())
            continue
        ok = re.match(r"^(ok|not ok)\s+\d+\s+-?\s*(?P<name>.+?)\s*$", line)
        if not ok:
            continue
        name = ok.group("name").removesuffix(" # SKIP").strip()
        outcome = (
            "skipped" if line.endswith("# SKIP") else "passed" if ok.group(1) == "ok" else "failed"
        )
        tests.append(ParsedTest(nodeid=name, outcome=outcome))
    return tests


def parse_go_test_json(text: str) -> list[ParsedTest]:
    """Parse ``go test -json`` events. Package-level events without a test are ignored."""
    by_name: dict[str, ParsedTest] = {}
    messages: dict[str, list[str]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = event.get("Test")
        action = event.get("Action")
        if not isinstance(name, str) or not isinstance(action, str):
            continue
        if action == "output" and isinstance(event.get("Output"), str):
            messages.setdefault(name, []).append(event["Output"])
        elif action in {"pass", "fail", "skip"}:
            elapsed = event.get("Elapsed")
            duration = float(elapsed) * 1000 if isinstance(elapsed, int | float) else 0.0
            outcome = {"pass": "passed", "fail": "failed", "skip": "skipped"}[action]
            blob = "".join(messages.get(name, [])).strip()
            by_name[name] = ParsedTest(
                nodeid=name,
                outcome=outcome,
                duration_ms=round(duration, 3),
                message=blob[:2000] if outcome == "failed" and blob else None,
            )
    return list(by_name.values())


def parse_cj_json_tests(text: str) -> list[ParsedTest] | None:
    """Parse one JSON object ``{"tests": [...]}`` from a CodeJudge harness."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.rfind("{")
        if start < 0:
            return None
        try:
            data = json.loads(text[start:])
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict) or not isinstance(data.get("tests"), list):
        return None
    parsed: list[ParsedTest] = []
    for item in data["tests"]:
        if not isinstance(item, dict) or "nodeid" not in item or "outcome" not in item:
            continue
        duration = item.get("duration_ms", 0.0)
        parsed.append(
            ParsedTest(
                nodeid=str(item["nodeid"]),
                outcome=str(item["outcome"]),
                duration_ms=float(duration) if isinstance(duration, int | float) else 0.0,
                message=item.get("message") if isinstance(item.get("message"), str) else None,
            )
        )
    return parsed
