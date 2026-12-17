"""Textual security scan for languages that Bandit and Semgrep do not cover.

This is a pre-filter on source text. It does not execute the candidate and it
does not claim the coverage of a language-specific scanner. A match is a
finding. No match is an empty list, and the stage says which scanner ran.
"""

from __future__ import annotations

import re

from codejudge.languages.common import ParsedDiagnostic
from codejudge.models import Severity

# (language, rule, severity, regex, message)
_RULES: tuple[tuple[str, str, Severity, re.Pattern[str], str], ...] = (
    (
        "javascript",
        "child-process",
        Severity.high,
        re.compile(r"\bchild_process\b|\bexecSync\s*\(|\bspawnSync\s*\("),
        "spawns a child process",
    ),
    (
        "javascript",
        "eval",
        Severity.high,
        re.compile(r"\beval\s*\(|\bnew\s+Function\s*\("),
        "evaluates a string as code",
    ),
    (
        "javascript",
        "dynamic-import",
        Severity.medium,
        re.compile(r"\bimport\s*\("),
        "dynamic import can load code chosen at runtime",
    ),
    (
        "typescript",
        "child-process",
        Severity.high,
        re.compile(r"\bchild_process\b|\bexecSync\s*\(|\bspawnSync\s*\("),
        "spawns a child process",
    ),
    (
        "typescript",
        "eval",
        Severity.high,
        re.compile(r"\beval\s*\(|\bnew\s+Function\s*\("),
        "evaluates a string as code",
    ),
    (
        "java",
        "runtime-exec",
        Severity.critical,
        re.compile(r"\bRuntime\s*\.\s*getRuntime\s*\(\s*\)\s*\.\s*exec\s*\(|\bProcessBuilder\s*\("),
        "starts an operating-system process",
    ),
    (
        "java",
        "script-engine",
        Severity.high,
        re.compile(r"\bScriptEngine\b|\bScriptEngineManager\b"),
        "loads a script engine",
    ),
    (
        "java",
        "reflection-setaccessible",
        Severity.medium,
        re.compile(r"\bsetAccessible\s*\(\s*true\s*\)"),
        "disables a JVM access check",
    ),
    (
        "go",
        "os-exec",
        Severity.critical,
        re.compile(r"\bos/exec\b|\bexec\s*\.\s*Command\s*\("),
        "starts an operating-system process",
    ),
    (
        "go",
        "unsafe",
        Severity.high,
        re.compile(r"\bunsafe\s*\.\s*(Pointer|Sizeof|Slice)\b"),
        "uses package unsafe",
    ),
    (
        "go",
        "plugin",
        Severity.high,
        re.compile(r"\bplugin\s*\.\s*Open\s*\("),
        "loads a native plugin",
    ),
    (
        "cpp",
        "command-injection",
        Severity.critical,
        re.compile(r"\bsystem\s*\(|\bpopen\s*\(|\bexec[lv]p?\s*\("),
        "passes a command to the shell or exec",
    ),
    (
        "cpp",
        "unchecked-buffer",
        Severity.high,
        re.compile(r"\b(strcpy|strcat|gets|sprintf)\s*\("),
        "uses an unbounded C string function",
    ),
    (
        "cpp",
        "reinterpret",
        Severity.medium,
        re.compile(r"\breinterpret_cast\s*<"),
        "reinterpret_cast bypasses the type system",
    ),
)


def scan_source(language: str, path: str, source: str) -> list[ParsedDiagnostic]:
    found: list[ParsedDiagnostic] = []
    for lang, rule, severity, pattern, message in _RULES:
        if lang != language:
            continue
        for match in pattern.finditer(source):
            line = source.count("\n", 0, match.start()) + 1
            found.append(
                ParsedDiagnostic(
                    file=path,
                    line=line,
                    message=message,
                    rule=rule,
                    severity=severity,
                    tool="codejudge-scan",
                )
            )
    return found


def penalty(findings: list[ParsedDiagnostic]) -> int:
    weight = {
        Severity.info: 0,
        Severity.low: 5,
        Severity.medium: 15,
        Severity.high: 40,
        Severity.critical: 60,
    }
    return min(100, sum(weight[item.severity] for item in findings))
