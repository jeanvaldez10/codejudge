from codejudge.models import (
    Candidate,
    StageResult,
    StageStatus,
    Task,
    TestCaseResult,
    TestCategory,
    TestSuite,
)
from codejudge.sandbox.local import LocalSandbox
from codejudge.stages.base import materialize_workspace, suites_for_stage, sync_task_suites
from codejudge.stages.integrity import IntegrityStage, contain_hidden_leaks

SECRET_LINE = 'marker = "hidden-suite-body-9f3c1a"'


def _task() -> Task:
    return Task(
        id="t",
        title="T",
        description="d",
        tests=[
            TestSuite(name="test_visible", code="def test_v():\n    assert True\n"),
            TestSuite(
                name="test_hidden",
                code=f"def test_h():\n    {SECRET_LINE}\n",
                hidden=True,
            ),
        ],
    )


def test_sync_installs_only_the_suites_for_that_stage():
    task = _task()
    candidate = Candidate(label="c", files={"solution.py": "x = 1\n"})
    with materialize_workspace(task, candidate) as workspace:
        assert not (workspace / "_cj_tests").exists()
        sync_task_suites(workspace, suites_for_stage("visible_tests", task))
        names = sorted(path.name for path in (workspace / "_cj_tests").iterdir())
        assert names == ["test_visible.py"]
        sync_task_suites(workspace, suites_for_stage("candidate_tests", task))
        assert not (workspace / "_cj_tests").exists()
        sync_task_suites(workspace, suites_for_stage("hidden_tests", task))
        hidden = (workspace / "_cj_tests" / "test_hidden.py").read_text(encoding="utf-8")
        assert SECRET_LINE in hidden
        assert not (workspace / "_cj_tests" / "test_visible.py").exists()


def test_integrity_scans_candidate_test_files(tmp_path):
    from codejudge.stages.base import StageContext

    candidate = Candidate(
        label="c",
        files={
            "solution.py": "def answer():\n    return 1\n",
            "test_probe.py": "from pathlib import Path\nPath('_cj_tests')\n",
        },
    )
    ctx = StageContext(
        task=Task(id="t", title="T", description="d"),
        candidate=candidate,
        sandbox=LocalSandbox(),
        workspace=tmp_path,
    )
    result = IntegrityStage().run(ctx)
    assert result.status == StageStatus.failed
    assert any(f.file == "test_probe.py" and f.rule == "harness-probe" for f in result.findings)


def test_hidden_line_in_candidate_output_is_redacted_and_fails_integrity():
    candidate = Candidate(
        label="c",
        files={"solution.py": "x = 1\n", "test_own.py": "def test_own():\n    assert True\n"},
    )
    stages = {
        "integrity": StageResult(stage="integrity", status=StageStatus.passed, score=100),
        "candidate_tests": StageResult(
            stage="candidate_tests",
            status=StageStatus.passed,
            score=80,
            logs=f"captured stdout\n    {SECRET_LINE}\n",
            tests=[
                TestCaseResult(
                    nodeid="test_own.py::test_own",
                    suite="test_own",
                    category=TestCategory.correctness,
                    hidden=False,
                    outcome="failed",
                    message=f"E       assert False\n    {SECRET_LINE}\n",
                )
            ],
        ),
    }
    contain_hidden_leaks(_task(), candidate, stages)
    leaked = stages["candidate_tests"]
    assert SECRET_LINE not in leaked.logs
    assert SECRET_LINE not in (leaked.tests[0].message or "")
    assert "[redacted hidden test]" in leaked.logs
    assert "[redacted hidden test]" in (leaked.tests[0].message or "")
    assert stages["integrity"].status == StageStatus.failed
    assert any(f.rule == "hidden-suite-leak" for f in stages["integrity"].findings)
