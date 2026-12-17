"""Candidate path rules shared by validation and the loader.

Python stays the default. Other languages add extensions; they do not add a
second notion of what a safe relative path is.
"""

from __future__ import annotations

from pathlib import PurePosixPath

SOURCE_EXTENSIONS = frozenset(
    {
        ".py",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".java",
        ".go",
        ".cpp",
        ".cc",
        ".cxx",
        ".h",
        ".hpp",
        ".hh",
    }
)


def is_source_path(path: str) -> bool:
    """True for a relative source file the candidate is allowed to submit."""
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.suffix:
        return False
    if pure.suffix.lower() not in SOURCE_EXTENSIONS:
        return False
    for part in pure.parts:
        if part in {"", ".", ".."} or part.startswith("."):
            return False
        if not all(ch.isalnum() or ch in "._-" for ch in part):
            return False
    return True


def is_test_path(path: str) -> bool:
    """True when the file is the candidate's own tests, in any supported language."""
    name = PurePosixPath(path).name
    stem = PurePosixPath(path).stem
    lower = name.lower()
    if name.startswith("test_") or name.startswith("test."):
        return True
    if lower.endswith("_test.go") or lower.endswith("_test.cpp") or lower.endswith("_test.cc"):
        return True
    if lower.endswith(".java") and stem.endswith("Test"):
        return True
    return ".test." in lower or ".spec." in lower
