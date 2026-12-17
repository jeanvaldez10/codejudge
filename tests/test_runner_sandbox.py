from pathlib import Path

from codejudge.models import ResourceLimits
from codejudge.sandbox.runner import RunnerRejected, RunnerSandbox, normalize_argv


def test_shell_is_rejected():
    try:
        normalize_argv(["sh", "-c", "echo hi"], python="python")
    except RunnerRejected:
        return
    raise AssertionError("shell was allowed")


def test_python_placeholder_uses_the_runner_interpreter():
    argv = normalize_argv(["{python}", "-c", "print(1)"], python=r"C:\Python\python.exe")
    assert argv[0].endswith("python.exe")


def test_runner_times_out_without_a_docker_socket(tmp_path: Path):
    sandbox = RunnerSandbox()
    limits = ResourceLimits(timeout_seconds=0.4, memory_mb=64, pids=16)
    result = sandbox.run(tmp_path, ["{python}", "-c", "import time; time.sleep(5)"], limits)
    assert result.timed_out
    assert result.exit_code == 124


def test_runner_captures_stdout(tmp_path: Path):
    sandbox = RunnerSandbox()
    result = sandbox.run(
        tmp_path, ["{python}", "-c", "print('ready')"], ResourceLimits(timeout_seconds=10)
    )
    assert result.ok
    assert "ready" in result.stdout
