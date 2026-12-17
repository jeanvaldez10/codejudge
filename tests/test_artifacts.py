import io
import json
import zipfile
from datetime import UTC, datetime

from codejudge.artifacts import ArtifactError, compare_runs, expire_runs, ingest_zip
from codejudge.benchmark import Manifest


def _zip(manifest: dict, results: dict[str, dict]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for task_id, report in results.items():
            archive.writestr(f"results/{task_id}.json", json.dumps(report))
    return buf.getvalue()


def _manifest() -> dict:
    return json.loads(
        Manifest(
            created_at="2020-01-01T00:00:00+00:00",
            tasks={"only": "x"},
            generators=["gen"],
            samples=1,
        ).model_dump_json()
    )


def _report(label: str, score: float) -> dict:
    return {
        "task_id": "only",
        "task_title": "only",
        "ranking": [label],
        "weights": {},
        "candidates": [
            {
                "label": label,
                "verdict": "pass",
                "gates_failed": [],
                "scorecard": {"overall": score, "security": "pass"},
                "stages": [{"stage": "hidden_tests", "status": "passed", "tests": []}],
                "effective_weights": {},
            }
        ],
    }


def test_zip_round_trip_and_compare(tmp_path):
    ingest_zip(tmp_path, "left", _zip(_manifest(), {"only": _report("gen#1", 90)}))
    ingest_zip(tmp_path, "right", _zip(_manifest(), {"only": _report("gen#1", 40)}))
    compared = compare_runs(tmp_path, "left", "right")
    assert compared["rows"][0]["left_mean_score"] == 90
    assert compared["rows"][0]["right_mean_score"] == 40
    removed = expire_runs(tmp_path, older_than_days=1, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert removed == ["left", "right"]


def test_zip_rejects_path_escape(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("../secret.txt", "nope")
        archive.writestr("manifest.json", "{}")
    try:
        ingest_zip(tmp_path, "bad", buf.getvalue())
    except ArtifactError as exc:
        assert "escapes" in str(exc)
    else:
        raise AssertionError("escaping zip member was stored")
