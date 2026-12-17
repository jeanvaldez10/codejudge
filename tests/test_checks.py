from codejudge.api.checks import annotations_for, check_conclusion
from codejudge.models import (
    CandidateReport,
    EvaluationReport,
    Finding,
    Scorecard,
    Severity,
    StageResult,
    StageStatus,
    Verdict,
)


def _report() -> EvaluationReport:
    return EvaluationReport(
        task_id="t",
        task_title="T",
        ranking=["A"],
        weights={},
        candidates=[
            CandidateReport(
                label="A",
                verdict=Verdict.failed,
                scorecard=Scorecard(overall=40),
                stages=[
                    StageResult(
                        stage="security",
                        status=StageStatus.failed,
                        findings=[
                            Finding(
                                tool="scan",
                                rule="runtime-exec",
                                message="starts a process",
                                severity=Severity.critical,
                                file="Solution.java",
                                line=4,
                            )
                        ],
                    )
                ],
            )
        ],
    )


def test_check_conclusion_follows_commit_state():
    assert check_conclusion("fail", 90, None) == "failure"
    assert check_conclusion("pass", 80, 70) == "success"
    assert check_conclusion("pass", 10, 70) == "failure"


def test_annotations_use_file_and_line():
    notes = annotations_for(_report())
    assert notes[0]["path"] == "Solution.java"
    assert notes[0]["start_line"] == 4
    assert notes[0]["annotation_level"] == "failure"
