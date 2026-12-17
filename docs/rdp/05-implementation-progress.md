# Implementation progress

Living tracker for the approved roadmap. Line counts are physical lines, measured from the tree. They are not a target.

## Completed

### M1 — Spec lock and hidden-test containment

All five slices are in the history through `dab2ebc`:

1. Gate caps and verdict-first rank.
2. `incomplete` for a stage crash, with overall left unset and pass@k excluding the sample.
3. `effective_weights` on each candidate.
4. Hidden suites are written only for the hidden-test command. Candidate tests are scanned, and a leaked hidden line fails integrity.
5. One file-size limit (`Settings.max_file_bytes`). A task with tests must include a correctness suite. `scoring.functional_from` was not added.

D11 (relative performance is one cohort) is documented and implemented in the scorer. It was not reopened.

### M2 — Operator defaults

- An empty `CODEJUDGE_API_TOKEN` is not privileged. `CODEJUDGE_ALLOW_OPEN_ACCESS=1` publishes hidden material only when no token is set. Compose does not set the flag.
- The dashboard loads `view=public`, stores the token from a header field in `localStorage["codejudge.token"]`, and uploads `<task.module>.py`.
- `apply_migrations` records schema version 1 and adds `submissions.lease_expires_at` on a database that predates the column. `claim_next` sets the lease. The worker refreshes it between stages. `finish_submission` writes only while that worker still owns a `running` row. `requeue_stale` uses the lease, not the age of `started_at`.
- `run_forever` warns when the database URL is SQLite.
- A missing `.codejudge.yml` posts commit status success, "codejudge not configured". A present but invalid file posts failure, "codejudge config invalid". Optional `fail_under` fails the status when the best overall is unset or below the threshold.
- The README deployment section states that the worker's Docker socket is host-root equivalent.

### M3 — Leaderboard

- `CODEJUDGE_RUNS_DIR` points at finished runs (`manifest.json` and `results/<task>.json`).
- `GET /api/runs` lists them. `GET /api/runs/{id}` returns `build_leaderboard` for that directory, including pass@k, mean score, security-failure rate, and pairwise significance.
- `POST /api/runs/{id}` stores a manifest and the per-task reports. It does not call `evaluate` and does not recompute relative performance.
- The dashboard Leaderboard page renders that payload, with loading, empty, and error states. pass@k stays on the server.

## R1–R7, first implementation

### R1 — Languages

`Task.language` accepts `javascript`, `typescript`, `java`, `go`, and `cpp`. `BuildStage`, the test stages, static analysis, security, and the textual integrity scan call `pack_for`. Python stages are unchanged. Parsers cover javac, tsc, g++, `go test -json`, Node syntax errors, and TAP. Example tasks are in `examples/languages/` so `tests/test_task_library.py` still only executes the Python library. A missing compiler returns stage `error`. Performance measurement is still the Python harness.

### R2 — Tenancy and retention

Migration version 2 adds nullable `owner_id` on tasks and submissions. `api_keys`, `retention_policies`, and `audit_events` are new tables. An owner key sees hidden tests only for that owner's tasks. Other callers stay on the public view. Retention removes source and can keep the scorecard. `get_engine` caches the resolved database URL, so a later settings change does not keep the first connection.

### R3 — Process isolation

`call_isolated` runs `candidate(*args)` in a fresh interpreter over a length-prefixed frame. The pytest harness still shares a process with the candidate. The AST denylist remains the pre-filter. This module is the seam R3 named; it is not yet the test runner.

### R4 — Runner sandbox

`CODEJUDGE_SANDBOX_BACKEND=runner` uses `RunnerSandbox`. argv0 is allowlisted, a timeout kills the process, and the Docker socket is not opened. Memory and PID limits are not enforced. `tests/test_docker_sandbox.py` was not run and is still the Docker contract.

### R5 — Generators

`OpenAIGenerator` takes a caller-supplied transport, retries, a token bucket, and an optional token-price estimate. `parse_generator("openai:...")` refuses to construct a live client inside the API process. No vendor call was made.

### R6 — Check Runs

`checks: true` in `.codejudge.yml` makes the worker create and complete a check run after the commit status. Annotations use finding file and line. Conclusion uses the same rule as commit status. GitHub is mocked in unit tests; no live check run was posted.

### R7 — Hosted artifacts

`ingest_zip` stores a manifest and per-task reports, rejects members that escape the directory, and caps the archive at 32 MiB. `compare_runs` places two stored leaderboards side by side and does not recompute relative performance. `expire_runs` deletes runs whose manifest timestamp is older than the window.

## Still open

- Run each non-Python reference solution on a host that has node, tsc, javac, go, and g++.
- Drive the Python test harness through `call_isolated` so a candidate call cannot import the test module.
- Make the runner pass the Docker isolation tests, or document a separate contract where cgroups are unavailable.
- `tests/test_docker_sandbox.py` on a Linux Docker host.

## Verification

Commands that were executed on this Windows host:

- `ruff check` on the M2 and M3 modules: passed.
- `mypy` on `db.py`, `worker.py`, `config.py`, `api/app.py`, `api/github.py`, `benchmark.py`: passed.
- `npx tsc -b` in `frontend`: passed.
- `pytest` on the unit modules, excluding `test_submit_process_and_fetch` and `test_webhook_end_to_end` (both need the local sandbox): **103 passed, 2 deselected**.

`tests/test_api.py::test_submit_process_and_fetch` was not re-run in that command. On the previous run it failed the Markdown row `| Security checks | Pass | Fail |` after producing the ranking. The local backend refuses `preexec_fn` on Windows. The assertion was not weakened. Docker tests were not run.

A coverage tool was not run. There is no coverage percentage to report.

## Line counts

| Area | Files | Lines |
|---|---|---|
| `src/**/*.py` | 46 | 6987 |
| `tests/**/*.py` | 25 | 2379 |
| `frontend/src` (ts, tsx, css) | 5 | 923 |
| `examples/languages` | 18 | 159 |

Documentation, `tasks/`, lockfiles, and `node_modules` are not in those counts.

## Known limitations

- SQLite is a single-worker database. The worker logs that when it sees a SQLite URL.
- Hidden material stays redacted until a token is set or `CODEJUDGE_ALLOW_OPEN_ACCESS=1` is set with no token.
- Relative performance is the cohort stored in one evaluation. The leaderboard does not mix machines.
- GitHub commit status remains. Check Runs are posted only when `.codejudge.yml` sets `checks: true`.
- Generation does not run inside the API process. `OpenAIGenerator` does not open a network client by itself.
- The runner sandbox does not enforce memory or PID limits.
- Non-Python reference solutions have not been executed on this host.
