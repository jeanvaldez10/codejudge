import json

import pytest
from fastapi.testclient import TestClient

from codejudge.api.app import app
from codejudge.benchmark import Manifest, RunUpload, build_leaderboard, save_uploaded_run
from codejudge.config import get_settings
from codejudge.models import (
    CandidateReport,
    EvaluationReport,
    Scorecard,
    StageResult,
    StageStatus,
    Verdict,
)


@pytest.fixture
def client():
    return TestClient(app)


def test_upload_matches_the_cli_leaderboard(client, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEJUDGE_RUNS_DIR", str(tmp_path))
    get_settings.cache_clear()
    # One solved sample and one incomplete sample. pass@1 must ignore the outage.
    tasks = {"only": "tasks/only"}
    manifest = Manifest(created_at="x", tasks=tasks, generators=["gen"], samples=2)
    solved = CandidateReport(
        label="gen#1",
        verdict=Verdict.passed,
        scorecard=Scorecard(overall=80, security="pass"),
        stages=[StageResult(stage="hidden_tests", status=StageStatus.passed)],
    )
    outage = CandidateReport(
        label="gen#2",
        verdict=Verdict.incomplete,
        scorecard=Scorecard(security="fail"),
        stages=[StageResult(stage="static_analysis", status=StageStatus.error)],
    )
    report = EvaluationReport(
        task_id="only",
        task_title="only",
        candidates=[solved, outage],
        ranking=["gen#1", "gen#2"],
        weights={},
    )
    payload = report.model_dump(mode="json")
    payload["generation_errors"] = {}
    body = {"manifest": json.loads(manifest.model_dump_json()), "results": {"only": payload}}
    created = client.post("/api/runs/demo", json=body)
    assert created.status_code == 201, created.text
    again = client.post("/api/runs/demo", json=body)
    assert again.status_code == 409
    listed = client.get("/api/runs").json()
    assert listed == {"configured": True, "runs": ["demo"]}
    served = client.get("/api/runs/demo").json()
    expected = build_leaderboard(tmp_path / "demo").model_dump(mode="json")
    assert served == expected
    assert served["generators"][0]["pass_at_1"] == 1.0
    assert served["generators"][0]["security_failure_rate"] == 0.0
    stored = json.loads((tmp_path / "demo" / "results" / "only.json").read_text(encoding="utf-8"))
    assert stored["candidates"][0]["scorecard"]["overall"] == 80


def test_runs_api_rejects_a_bad_upload(client, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEJUDGE_RUNS_DIR", str(tmp_path))
    get_settings.cache_clear()
    manifest = {"created_at": "x", "tasks": {"a": "tasks/a"}, "generators": ["g"], "samples": 1}
    missing = client.post("/api/runs/ok-name", json={"manifest": manifest, "results": {}})
    assert missing.status_code == 422
    spaced = client.post("/api/runs/has%20space", json={"manifest": manifest, "results": {}})
    assert spaced.status_code == 422
    # ".." is normalized by the HTTP stack before the handler, so it cannot name a run.
    dotted = client.post("/api/runs/..", json={"manifest": manifest, "results": {}})
    assert dotted.status_code == 404
    try:
        save_uploaded_run(
            tmp_path,
            "nested/id",
            RunUpload.model_validate({"manifest": manifest, "results": {}}),
        )
    except ValueError as exc:
        assert "path segment" in str(exc)
    else:
        raise AssertionError("nested run id was accepted")


def test_unconfigured_runs_dir_is_empty(client, monkeypatch):
    monkeypatch.setenv("CODEJUDGE_RUNS_DIR", "")
    get_settings.cache_clear()
    assert client.get("/api/runs").json() == {"configured": False, "runs": []}
    assert client.get("/api/runs/demo").status_code == 404
