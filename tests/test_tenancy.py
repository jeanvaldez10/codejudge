from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from codejudge.api.app import app
from codejudge.config import get_settings
from codejudge.db import SubmissionRow, session_scope, utcnow
from codejudge.tenancy import (
    apply_retention,
    hash_token,
    issue_api_key,
    resolve_owner,
    revoke_api_key,
    set_retention,
)


def test_owner_key_resolves_and_revokes():
    with session_scope() as s:
        raw = issue_api_key(s, "acme")
    assert resolve_owner(f"Bearer {raw}") == "acme"
    assert resolve_owner("Bearer not-a-key") is None
    with session_scope() as s:
        assert revoke_api_key(s, "acme", raw)
    assert resolve_owner(f"Bearer {raw}") is None


def test_retention_drops_source_and_keeps_the_scorecard():
    with session_scope() as s:
        set_retention(s, "acme", retain_days=7, keep_scorecard=True)
        row = SubmissionRow(
            task_id="t",
            owner_id="acme",
            status="completed",
            task_spec={},
            request={"candidates": [{"label": "A", "files": {"solution.py": "print(1)"}}]},
            report={
                "task_id": "t",
                "task_title": "T",
                "candidates": [
                    {
                        "label": "A",
                        "verdict": "pass",
                        "gates_failed": [],
                        "scorecard": {"overall": 80},
                        "stages": [{"stage": "build", "logs": "secret source"}],
                        "effective_weights": {},
                    }
                ],
                "ranking": ["A"],
                "weights": {},
            },
            finished_at=utcnow() - timedelta(days=30),
        )
        s.add(row)
        s.flush()
        row_id = row.id
        assert apply_retention(s) == 1
    with session_scope() as s:
        stored = s.get(SubmissionRow, row_id)
        assert stored is not None
        assert stored.request["candidates"] == [{"label": "A"}]
        assert stored.report["candidates"][0]["scorecard"]["overall"] == 80
        assert stored.report["candidates"][0]["stages"] == []
        assert apply_retention(s) == 0


@pytest.fixture
def client():
    return TestClient(app)


def test_owner_sees_only_their_hidden_task(client, monkeypatch, task):
    monkeypatch.setenv("CODEJUDGE_API_TOKEN", "operator")
    get_settings.cache_clear()
    issued = client.post("/api/owners/acme/keys", headers={"Authorization": "Bearer operator"})
    assert issued.status_code == 200, issued.text
    key = issued.json()["token"]
    spec = task.model_dump(mode="json")
    created = client.put(
        f"/api/tasks/{task.id}",
        json=spec,
        headers={"Authorization": f"Bearer {key}"},
    )
    assert created.status_code == 200, created.text
    hidden = client.get(f"/api/tasks/{task.id}", headers={"Authorization": f"Bearer {key}"}).json()
    assert any(item["hidden"] for item in hidden["tests"])
    public = client.get(f"/api/tasks/{task.id}").json()
    assert all(not item["hidden"] for item in public["tests"])
    other = client.post("/api/owners/other/keys", headers={"Authorization": "Bearer operator"})
    other_key = other.json()["token"]
    stolen = client.get(f"/api/tasks/{task.id}", headers={"Authorization": f"Bearer {other_key}"}).json()
    assert all(not item["hidden"] for item in stolen["tests"])


def test_token_hash_is_not_the_token():
    assert hash_token("cj_secret") != "cj_secret"
