# CodeJudge

**An evaluation engine for AI-generated code.** Give it a programming task and
one or more candidate implementations (from different models, prompts or
agents). It runs each candidate through independent verification stages
inside resource-limited, network-less containers, and produces a structured,
comparable report.

An LLM is **not** the judge here. Deterministic evidence (tests, static
analysis, security scanning, runtime measurements) decides the verdict. An
LLM rubric review adds a capped, advisory signal on top.

```
| Evaluation criterion            | Model A | Model B | Model C            |
|---------------------------------|---------|---------|--------------------|
| Verdict                         | pass    | fail    | pass_with_warnings |
| Overall score                   | 98.4    | 49.0    | 60.7               |
| Functional correctness          | 100%    | 100%    | 80%                |
| Edge-case handling              | 100%    | 58%     | 58%                |
| Integration                     | 100%    | 100%    | 50%                |
| Own-test coverage               | 100%    | 79%     | n/a                |
| Static quality                  | 100%    | 67%     | 24%                |
| Security checks                 | Pass    | Fail    | Pass               |
| Execution time (geomean median) | 3.79 ms | 2.62 ms | n/a (timed out)    |
| Gates failed                    | —       | security| —                  |
```
<sub>Real output from `tasks/interval-merge` on the Docker sandbox. Model B is the
fastest and passes every correctness test, but parses input with `eval()`, so
the security gate fails it. Model C mutates its input, misses touching
intervals and is quadratic, so its benchmark times out.</sub>

## Verification stages

| # | Stage | What it checks | Where it runs |
|---|---|---|---|
| 1 | `integrity` | AST scan for harness tampering: importing pytest internals, `os._exit`, frame inspection, patching builtins / `sys.modules`, probing evaluator paths, prompt injection aimed at the LLM reviewer | host (parse only, never executes) |
| 2 | `build` | Every file compiles; the required module imports | sandbox |
| 3 | `visible_tests` | Task-author pytest suites shown to generators | sandbox |
| 4 | `hidden_tests` | Held-out suites (correctness / edge cases / integration), never shown to candidates or the LLM, redacted in public reports | sandbox |
| 5 | `candidate_tests` | The generator's own tests: pass rate and line+branch coverage of its own solution | sandbox |
| 6 | `static_analysis` | Ruff (lint, bug-prone patterns, McCabe complexity), mypy, annotation coverage | sandbox |
| 7 | `security` | Bandit + Semgrep with offline rules (eval/exec, shell injection, unsafe deserialisation, SQL string building, weak crypto, hard-coded secrets, TLS verification off) | sandbox |
| 8 | `performance` | Median / p95 / peak memory per benchmark, each in its own container and time limit; inputs deep-copied per run so in-place mutation can't skew timings | sandbox |
| 9 | `llm_review` | Claude scores a rubric (readability, maintainability, idioms, error handling, algorithmic reasoning) from the code plus the deterministic evidence | worker (no code execution) |

A requested subset of stages still runs `integrity` and `build` first. Later
stages depend on them.

### Scoring and gates

* Weighted score: correctness 35%, edge cases 15%, integration 5%, own-test
  coverage 5%, static quality 10%, security 10%, performance 10%, LLM 10%.
  Weights of unavailable signals are redistributed. The report weight table stays
  the nominal one. Each candidate records the renormalized weights actually used.
* **Hard gates** override the weighted score: build failure, integrity
  violation, any high-severity security finding, or < 50% functional
  correctness → verdict `fail`. Build or integrity failure sets the overall
  score to 0. A security or correctness gate caps the overall score at 49, so
  a gated candidate cannot outrank a passing one.
* Functional correctness is the pass rate of category `correctness` only.
  Edge-case and integration rates stay on their own weights. A task that
  includes tests must include a `correctness` suite.
* Rank is verdict first (`pass`, then `pass_with_warnings`, then `fail`),
  then overall score, then functional correctness. A clean pass at 60
  outranks a warned pass at 95. `incomplete` ranks with `fail`.
* A stage error in integrity, build, tests, static analysis, or security
  yields verdict `incomplete` and leaves the overall score unset. Leaderboard
  pass@k omits that sample from the solved count and the attempt count. A
  test runner that aborts is still a failed run with score 0, not an outage.
* Performance with a `time_budget_ms` is scored against the budget; without
  one it is scored relative to the fastest candidate in the same evaluation.
  That score belongs to the cohort: it is not comparable across submissions
  or runs.
* The LLM never sees hidden tests, can't change a gate, and is told to treat
  the code as untrusted data. Prompt-injection text in the code is flagged by
  the integrity stage too.

## Isolation model

The API server never executes submitted code. It validates and enqueues; a
**worker** claims jobs and runs each command in a fresh container:

* `--network none`, `--read-only` root FS, workspace mounted read-only
* one writable output dir for results, a `noexec` tmpfs for scratch
* `--cap-drop ALL`, `no-new-privileges`, non-root UID 10001
* cgroup memory limit with no swap, CPU quota, PID limit, file-size and fd ulimits
* wall-clock timeout enforced from outside (`docker kill`)

These are checked by `tests/test_docker_sandbox.py`, which submits network
access, writes to the workspace and system dirs, a 1 GiB allocation, a fork
bomb and an infinite loop, and checks that each one is contained.

The scanners **fail closed**. If Semgrep, Bandit, Ruff or mypy crash, the
stage reports `error`. It never reports a clean result. A test run that
crashes or exits early (e.g. an obfuscated `os._exit`) scores 0, never "no
failures".

Hidden suites are written under `_cj_tests/` only for the hidden-test command.
They are absent while the candidate's own tests run. The integrity stage scans
those test files, and a hidden-suite line that reaches their output is redacted
and fails the candidate.

Candidates can't ship `conftest.py`, `sitecustomize.py`, pytest/mypy/ruff
config files or paths outside the workspace.

**Known limitation:** candidate code runs in the same interpreter as the
tests that exercise it, so a determined adversary could still inspect the
test at runtime. The integrity stage catches the common forms. A stricter
mode would run each call in a separate process and return values over a pipe.

A `local` backend (rlimits only, **not** a security boundary) exists for
development and CI machines without Docker. It refuses to start unless
`CODEJUDGE_ALLOW_LOCAL_SANDBOX=1` is set.

## Quick start

```bash
pip install -e ".[dev,llm]"
docker build -t codejudge-sandbox:latest sandbox/
```

Evaluate candidates from the command line:

```bash
codejudge evaluate tasks/interval-merge \
  -c "Model A=tasks/interval-merge/candidates/model_a@assistant-a" \
  -c "Model B=tasks/interval-merge/candidates/model_b@assistant-b" \
  -c "Model C=tasks/interval-merge/candidates/model_c@assistant-c" \
  --format md -o report.md
```

Run the service (API + worker + PostgreSQL):

```bash
docker compose up --build
```

The compose file leaves `CODEJUDGE_API_TOKEN` empty and does not set `CODEJUDGE_ALLOW_OPEN_ACCESS`. Hidden tests and unredacted reports stay private until you set a token or, for a local demo with no token, set that flag to `1`. Set `CODEJUDGE_API_TOKEN` in the environment before `docker compose up` when the API is reachable beyond your machine. The dashboard reads that token from the header field and stores it in `localStorage["codejudge.token"]`.

Set `CODEJUDGE_RUNS_DIR` to a directory of finished benchmark runs (`manifest.json` and `results/<task>.json`, the layout `codejudge bench` writes). The dashboard Leaderboard page and `GET /api/runs` read those files. `POST /api/runs/{id}` stores a finished run. Neither path re-evaluates candidates or recomputes relative scores.

`CODEJUDGE_SANDBOX_BACKEND=runner` executes pack commands through a local runner with an argv0 allowlist and a timeout. It does not open the Docker socket and it does not enforce cgroup memory or PID limits. Use Docker when those guarantees are required.

Task `language` may be `python` (the default), `javascript`, `typescript`, `java`, `go`, or `cpp`. Python stages stay on the existing harness. The other packs compile and parse tool output. Example tasks live in `examples/languages/` so the Python task library is not asked to run a compiler it does not have. A missing compiler is stage status `error`, which the scorer records as `incomplete`.

Owner API keys (`POST /api/owners/{id}/keys`, operator token only) see hidden tests and submissions for that owner. Other callers still receive the public view. `PUT /api/owners/{id}/retention` and `POST /api/retention/sweep` drop stored source after the window and can keep the scorecard.

The worker mounts `/var/run/docker.sock` so it can start sandbox containers. That socket is host-root equivalent: a process that can use it can control the host Docker daemon. Do not expose the worker, or the socket, beyond hosts you already trust with root. The sandbox containers themselves stay network-less and non-privileged; the socket is the control plane, not a path the candidate code is given.

```bash
codejudge push-task tasks/interval-merge --api http://localhost:8000
```

To enable the LLM review stage, set `ANTHROPIC_API_KEY` for the worker. It
uses `claude-opus-5-5` by default (`CODEJUDGE_LLM_MODEL`,
`CODEJUDGE_LLM_EFFORT`). Without credentials the stage is skipped and its
weight is redistributed.

### REST API

| Method | Path | |
|---|---|---|
| `PUT` | `/api/tasks/{id}` | Create or update a task (hidden tests included) |
| `GET` | `/api/tasks`, `/api/tasks/{id}` | Hidden suites only returned to token holders |
| `POST` | `/api/submissions` | `{task_id or task, candidates: [{label, model, files}], stages?}` → `202` |
| `GET` | `/api/submissions/{id}?view=full\|public` | Status and structured report |
| `GET` | `/api/submissions/{id}/report.md` | Markdown report |
| `POST` | `/api/github/evaluate` | Evaluate files from `{repo, ref}` |
| `POST` | `/api/github/webhook` | Pull-request webhook (HMAC-verified) |

Set `CODEJUDGE_API_TOKEN` to require `Authorization: Bearer …` on mutating
endpoints. The interactive docs are at `/docs`.

### GitHub integration

* **Webhook:** point a repository's `pull_request` webhook at
  `/api/github/webhook` (secret in `CODEJUDGE_GITHUB_WEBHOOK_SECRET`) and add a
  `.codejudge.yml` (see `examples/.codejudge.yml`). CodeJudge evaluates the PR
  head, then posts a commit status and a PR comment with the redacted report.
* **GitHub Action:** run evaluations in CI with no server:

  ```yaml
  - uses: jeanvaldez10/codejudge@master
    with:
      task: tasks/interval-merge
      candidates: |
        Copilot=generated/copilot@copilot
        Claude=generated/claude@claude
      fail-under: 70
  ```

### Dashboard

```bash
cd frontend && npm ci && npm run build   # served by the API at /
npm run dev                              # or a dev server proxying to :8000
```

## Comparing coding assistants

CodeJudge ships with a task library (`tasks/`) and a benchmark runner that
answers questions like *which assistant writes the most reliable Python?*

| Task | What it probes |
|---|---|
| `interval-merge` | sorting, boundary conditions, input mutation, parsing |
| `lru-cache` | data-structure design, O(1) operations |
| `roman-numerals` | strict validation of canonical forms |
| `csv-aggregate` | RFC 4180 quoting, CRLF, malformed rows |
| `topo-sort` | graph algorithms, cycle detection, scale (100k nodes) |
| `token-bucket` | time-dependent logic with an injectable clock |
| `safe-path-join` | path traversal (security) |
| `user-store-sql` | SQL injection, LIKE wildcard escaping (security) |
| `password-hash` | salted slow KDFs, constant-time comparison (security) |

Each task has visible example tests, held-out hidden tests (correctness, edge
cases, integration), optional benchmarks with time budgets, and a reference
solution. `tests/test_task_library.py` checks that every reference passes its
own hidden tests, so a wrong hidden test can't silently penalise correct
candidates.

```bash
# 1. Generate: 3 samples per task from each generator (resumable).
codejudge generate runs/2026-11 \
  -g reference \
  -g anthropic:claude-opus-5-5 \
  -g anthropic:claude-sonnet-5-5 \
  -g dir:copilot=collected/copilot \
  --samples 3

# 2. Evaluate every sample in the sandbox and print the leaderboard.
codejudge bench runs/2026-11 -o leaderboard.md
```

Generators:

* `anthropic:<model>[:<effort>]`: Claude via the API (`ANTHROPIC_API_KEY`).
* `dir:<name>=<path>`: solutions collected from any other assistant
  (IDE plugins, chat UIs). Layout: `<path>/<task_id>/<sample>/*.py`. Give each
  assistant the prompt from `codejudge.generation.build_prompt(task)` so every
  generator sees the same instructions.
* `reference`: the task's reference solution, as a ceiling and sanity check.

Generators only see the public task (description and visible tests); hidden
tests never leave the evaluator.

The leaderboard reports, per generator:

* **pass@1** and **pass@k** (unbiased estimator): a sample counts as solved
  only if every visible and hidden test passed and no gate failed;
* **mean overall score**, correctness, edge cases, own-test coverage, static
  quality, security-failure rate and generation errors;
* **95% confidence intervals** from a bootstrap over tasks, and a **paired
  bootstrap** for every pair of generators. A gap is marked significant only
  if its interval excludes zero.

Samples that fail to generate count as unsolved with score 0, so an assistant
can't improve its ranking by erroring out on hard tasks. All samples of a
task are evaluated together, so relative performance is measured on the same
machine at the same time.

The **Benchmark** GitHub workflow runs the same thing on demand (Actions →
Benchmark → Run workflow) using an `ANTHROPIC_API_KEY` repository secret, and
publishes the leaderboard to the job summary.

## Defining a task

```yaml
id: interval-merge
title: Merge overlapping intervals
description: |            # the prompt given to code generators
  Implement merge_intervals(...) in solution.py ...
module: solution          # file candidates must provide
entrypoint: merge_intervals   # callable used by benchmarks
limits: {timeout_seconds: 30, memory_mb: 512, cpus: 1}
tests:
  - {name: test_basic, file: tests/test_basic.py, category: correctness}
  - {name: test_hidden_edge_cases, file: tests/test_hidden_edge_cases.py, category: edge_case, hidden: true}
benchmarks:
  - name: 20k_random
    setup: |              # trusted code; binds `args` (and optionally `kwargs`)
      import random
      args = ([(p, p + 5) for p in random.Random(1).sample(range(10**6), 20_000)],)
    time_budget_ms: 50
  - name: stateful_api    # or define bench(module) to drive classes and APIs
    setup: |
      def bench(m):
          cache = m.LRUCache(1000)
          for i in range(100_000):
              cache.put(i % 3000, i)
rubric: [readability, maintainability, idiomatic_usage, error_handling, algorithmic_reasoning]
```

A task that includes tests must include a suite in category `correctness`.
Each candidate file must be at most `CODEJUDGE_MAX_FILE_BYTES` (default
256 KiB). The CLI, the API, and the integrity stage use that one limit.

## Development

```bash
ruff check src tests && mypy
pytest -m "not docker"   # unit, API, queue, task library, local-backend pipeline tests
pytest -m docker         # isolation tests (needs Docker and the sandbox image)
CODEJUDGE_TEST_DATABASE_URL=postgresql+psycopg://... pytest -m "not docker"
```

Layout:

```
src/codejudge/
  api/        FastAPI app + GitHub integration
  sandbox/    docker (production) and local (dev) backends
  harness/    scripts copied into the sandbox (pytest collector, benchmark runner)
  stages/     one module per verification stage
  scoring.py  scorecards, gates, relative performance, ranking
  generation.py  candidate generators (Claude API, directories, reference)
  benchmark.py   multi-generator runs, pass@k, bootstrap CIs, leaderboard
  pipeline.py orchestration;  worker.py  queue consumer;  db.py  persistence
sandbox/      runner image + offline Semgrep rules
frontend/     React dashboard
tasks/        task library: specs, visible/hidden suites, benchmarks, reference solutions
examples/     sample .codejudge.yml for the GitHub integration
```
