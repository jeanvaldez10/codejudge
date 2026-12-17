from pathlib import Path

from codejudge.languages.pack import pack_for
from codejudge.languages.parsers import (
    parse_gcc,
    parse_go_build,
    parse_go_test_json,
    parse_javac,
    parse_node_syntax,
    parse_tap,
    parse_tsc,
)
from codejudge.languages.security_scan import scan_source
from codejudge.loader import load_candidate, load_task
from codejudge.models import Candidate, ResourceLimits, StageStatus, Task
from codejudge.sandbox.base import ExecResult
from codejudge.stages.base import StageContext
from codejudge.stages.build import BuildStage

ROOT = Path(__file__).resolve().parents[1] / "examples" / "languages"


def test_reference_examples_load():
    for name in ("js-sum", "ts-sum", "java-sum", "go-sum", "cpp-sum"):
        task = load_task(ROOT / name)
        ref = load_candidate(f"reference={ROOT / name / 'reference'}")
        assert task.language != "python"
        assert ref.solution_files()


def test_compilers_parse_real_diagnostics():
    javac = parse_javac("Solution.java:3: error: cannot find symbol\n  symbol: method add")
    assert javac[0].line == 3 and javac[0].tool == "javac"
    tsc = parse_tsc(
        "solution.ts(4,1): error TS2322: Type 'string' is not assignable to type 'number'."
    )
    assert tsc[0].rule == "TS2322"
    gcc = parse_gcc("solution.cpp:2:5: error: 'x' was not declared in this scope")
    assert gcc[0].severity.value == "high"
    go = parse_go_build("solution.go:4:2: undefined: Add")
    assert "undefined" in go[0].message
    node = parse_node_syntax("SyntaxError: Unexpected token\n    at wrapSafe\nsolution.js:3\n")
    assert node[0].file == "solution.js" and node[0].line == 3


def test_tap_and_go_test_json():
    tap = parse_tap("ok 1 - adds\nnot ok 2 - empty\n  ---\n  message: boom\n  ...\n")
    assert [item.outcome for item in tap] == ["passed", "failed"]
    assert tap[1].message == "boom"
    events = "\n".join(
        [
            '{"Action":"run","Test":"TestAdd"}',
            '{"Action":"fail","Test":"TestAdd","Elapsed":0.01}',
        ]
    )
    parsed = parse_go_test_json(events)
    assert parsed[0].nodeid == "TestAdd" and parsed[0].outcome == "failed"
    rewritten = pack_for("go").parse_tests(events, ["_cj_tests/test_add_test.go"])
    assert rewritten[0].nodeid == "test_add::TestAdd"


def test_security_scan_flags_process_start():
    found = scan_source("java", "Solution.java", "Runtime.getRuntime().exec(cmd);")
    assert found and found[0].rule == "runtime-exec"
    assert scan_source("java", "Solution.java", "return a + b;") == []


class _FakeSandbox:
    name = "fake"

    def __init__(self, result: ExecResult) -> None:
        self.result = result
        self.commands: list[list[str]] = []

    def run(self, workspace, command, limits, env=None):
        self.commands.append(command)
        return self.result

    def check(self) -> None:
        return None


def test_javascript_build_uses_node_and_fails_closed_on_syntax_error(tmp_path: Path):
    task = Task(
        id="js-sum",
        title="Sum",
        description="add",
        language="javascript",
        module="solution",
        limits=ResourceLimits(),
    )
    candidate = Candidate(label="A", files={"solution.js": "function add( {"})
    sandbox = _FakeSandbox(
        ExecResult(
            1,
            "",
            "SyntaxError: Unexpected token\nsolution.js:1\n",
            3.0,
        )
    )
    ctx = StageContext(task, candidate, sandbox, tmp_path)  # type: ignore[arg-type]
    result = BuildStage().run(ctx)
    assert sandbox.commands[0][:2] == ["node", "--check"]
    assert result.status == StageStatus.failed
    assert result.findings[0].tool == "node"


def test_missing_toolchain_is_an_error_not_a_pass(tmp_path: Path):
    task = Task(
        id="js-sum",
        title="Sum",
        description="add",
        language="javascript",
        module="solution",
        limits=ResourceLimits(),
    )
    candidate = Candidate(
        label="A", files={"solution.js": "module.exports = { add(a, b) { return a + b } }"}
    )
    sandbox = _FakeSandbox(ExecResult(127, "", "node: not found", 1.0))
    ctx = StageContext(task, candidate, sandbox, tmp_path)  # type: ignore[arg-type]
    result = BuildStage().run(ctx)
    assert result.status == StageStatus.error
