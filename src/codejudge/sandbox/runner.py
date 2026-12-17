"""Sandbox backend that talks to a local runner instead of the Docker socket.

The runner accepts a command, applies a timeout, and returns stdout, stderr,
and the exit code. It does not mount ``/var/run/docker.sock``. It is a
narrower control plane than Docker: argv0 must be on an allowlist, and the
candidate command is the one the language pack built, not a shell string
from the submission.

Resource limits other than timeout are recorded and, on this backend, not
enforced with cgroups. Callers that need the Docker guarantees keep using
``DockerSandbox``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from codejudge.models import ResourceLimits
from codejudge.sandbox.base import MAX_STREAM_BYTES, ExecResult, Sandbox, truncate

# Interpreters and compilers the packs invoke. Shells are absent on purpose.
ALLOWED_ARGV0 = frozenset(
    {
        "python",
        "python3",
        "node",
        "tsc",
        "javac",
        "java",
        "go",
        "g++",
        "clang++",
        "ruff",
        "mypy",
        "bandit",
        "semgrep",
    }
)


class RunnerRejected(ValueError):
    """The command is not on the runner allowlist."""


def normalize_argv(command: list[str], *, python: str) -> list[str]:
    if not command:
        raise RunnerRejected("empty command")
    argv = [("python" if part == "{python}" else part) for part in command]
    # Placeholders other than {python} are docker-backend paths. The runner
    # uses the host workspace directly, so drop them if a pack left one in.
    argv = [part for part in argv if part not in {"{workspace}", "{out}", "{rules}"}]
    program = Path(argv[0]).name.lower()
    program = program.removesuffix(".exe")
    if program not in ALLOWED_ARGV0:
        raise RunnerRejected(f"{argv[0]!r} is not an allowed runner program")
    if program == "python":
        argv[0] = python
    return argv


def execute(workspace: Path, argv: list[str], limits: ResourceLimits) -> ExecResult:
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            cwd=workspace,
            capture_output=True,
            timeout=limits.timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        duration = (time.perf_counter() - start) * 1000
        stdout = exc.stdout or b""
        stderr = exc.stderr or b""
        return ExecResult(
            exit_code=124,
            stdout=truncate(stdout if isinstance(stdout, bytes) else b""),
            stderr=truncate(stderr if isinstance(stderr, bytes) else b""),
            duration_ms=round(duration, 1),
            timed_out=True,
        )
    duration = (time.perf_counter() - start) * 1000
    return ExecResult(
        exit_code=proc.returncode,
        stdout=truncate(proc.stdout),
        stderr=truncate(proc.stderr),
        duration_ms=round(duration, 1),
    )


class RunnerSandbox(Sandbox):
    """In-process client of :func:`execute`. No Docker socket is opened."""

    name = "runner"

    def __init__(self, python: str | None = None) -> None:
        self.python = python or sys.executable

    def run(
        self,
        workspace: Path,
        command: list[str],
        limits: ResourceLimits,
        *,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        del env  # the runner does not forward candidate-controlled environments
        try:
            argv = normalize_argv(command, python=self.python)
        except RunnerRejected as exc:
            return ExecResult(127, "", str(exc), 0.0)
        return execute(workspace, argv, limits)

    def check(self) -> None:
        return None


def serve_stdio() -> int:
    """One-shot process used by tests and by a supervisor that wants a subprocess boundary."""
    request = json.loads(sys.stdin.read() or "{}")
    workspace = Path(request["workspace"])
    limits = ResourceLimits.model_validate(request.get("limits") or {})
    try:
        argv = normalize_argv(list(request["command"]), python=sys.executable)
    except RunnerRejected as exc:
        sys.stdout.write(json.dumps({"exit_code": 127, "stdout": "", "stderr": str(exc)}))
        return 0
    result = execute(workspace, argv, limits)
    sys.stdout.write(
        json.dumps(
            {
                "exit_code": result.exit_code,
                "stdout": result.stdout[:MAX_STREAM_BYTES],
                "stderr": result.stderr[:MAX_STREAM_BYTES],
                "timed_out": result.timed_out,
                "duration_ms": result.duration_ms,
            }
        )
    )
    return 0
