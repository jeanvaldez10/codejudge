"""Ingest a finished benchmark directory from a zip archive.

The archive's reports are stored as produced. Nothing here calls the scorer's
relative-performance pass, so samples from different machines stay in the
cohort that measured them.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from codejudge.benchmark import Manifest, RunUpload, build_leaderboard, save_uploaded_run

MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_MEMBERS = 200


class ArtifactError(ValueError):
    """The archive is not a finished run we can store."""


def _safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise ArtifactError(f"archive has more than {MAX_MEMBERS} members")
    total = 0
    for info in infos:
        name = info.filename
        if info.is_dir():
            continue
        if name.startswith("/") or ".." in Path(name).parts or name.startswith("\\"):
            raise ArtifactError(f"archive member escapes the run directory: {name}")
        total += info.file_size
        if total > MAX_ARCHIVE_BYTES:
            raise ArtifactError("archive expands past 32 MiB")
    return [info for info in infos if not info.is_dir()]


def ingest_zip(root: Path, run_id: str, payload: bytes) -> Path:
    """Store ``manifest.json`` and ``results/<task>.json`` from a zip."""
    if len(payload) > MAX_ARCHIVE_BYTES:
        raise ArtifactError("archive is larger than 32 MiB")
    tmp = root / f".{run_id}.zip"
    tmp.write_bytes(payload)
    try:
        with zipfile.ZipFile(tmp) as archive:
            members = _safe_members(archive)
            names = {info.filename.replace("\\", "/") for info in members}
            if "manifest.json" not in names:
                raise ArtifactError("archive has no manifest.json")
            manifest = Manifest.model_validate_json(archive.read("manifest.json"))
            results: dict[str, dict] = {}
            for info in members:
                name = info.filename.replace("\\", "/")
                if not name.startswith("results/") or not name.endswith(".json"):
                    continue
                task_id = name.removeprefix("results/").removesuffix(".json")
                if "/" in task_id:
                    raise ArtifactError(f"nested result path is not a task id: {name}")
                results[task_id] = json.loads(archive.read(info))
    finally:
        tmp.unlink(missing_ok=True)
    return save_uploaded_run(root, run_id, RunUpload(manifest=manifest, results=results))


def compare_runs(root: Path, left_id: str, right_id: str) -> dict[str, object]:
    """Place two stored leaderboards side by side. Scores are not recomputed."""
    left = build_leaderboard(root / left_id)
    right = build_leaderboard(root / right_id)
    right_by_name = {item.generator: item for item in right.generators}

    rows = []
    for item in left.generators:
        other = right_by_name.get(item.generator)
        rows.append(
            {
                "generator": item.generator,
                "left_pass_at_1": item.pass_at_1,
                "right_pass_at_1": None if other is None else other.pass_at_1,
                "left_mean_score": item.mean_score,
                "right_mean_score": None if other is None else other.mean_score,
            }
        )
    return {
        "left": left_id,
        "right": right_id,
        "rows": rows,
        "note": "Each column is the leaderboard stored for that run. Relative performance was not recomputed.",
    }


def expire_runs(root: Path, *, older_than_days: int, now: datetime | None = None) -> list[str]:
    """Delete run directories whose manifest ``created_at`` is older than the window.

    ``created_at`` must be an ISO-8601 timestamp. Unparseable manifests are left in place.
    """
    if older_than_days < 1:
        raise ValueError("older_than_days must be positive")
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(days=older_than_days)
    removed: list[str] = []
    if not root.is_dir():
        return removed
    for child in root.iterdir():
        manifest_path = child / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            created = datetime.fromisoformat(
                json.loads(manifest_path.read_text(encoding="utf-8"))["created_at"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created < cutoff:
            shutil.rmtree(child)
            removed.append(child.name)
    return sorted(removed)
