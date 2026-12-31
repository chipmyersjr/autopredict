# Historical data foundation and score-aware Elo — backend

Area status: `in_progress`

Build the canonical basketball dataset, repair weekly discovery and settlement, and execute an immutable locally trained Elo artifact through the existing run worker.

Governing scope and acceptance: [historical data foundation and Elo, §§1–9](../../../design/13_historical_data_foundation_elo.html). Apply the existing [basketball ingress](../../../design/8_1_ncaa_basketball_ingress.html), [shared strategy catalog](../../../design/4_shared_strategies.html), [versioning and evaluation](../../../design/7_evaluation_rag_props_versioning_self_reflection.html) and [dark UI](../../../design/10_dark_ui_refresh.html) conventions. Cross-area dependencies refer to the [frontend plan](../front_end/plan.md).

## Task checklist

- [x] BE-01 — Canonical schema and identity
  - Status: complete
  - Scope (phase 1): Extend models and Alembic migrations per §4. Keep existing game IDs and display names, represent day precision explicitly, and add league-scoped provider links, season memberships, player/team stats, snapshots, optional records and research lines. Add durable partition, conflict and job records.
  - Dependencies: None.
  - Acceptance criteria: Old games, quotes, bets and prediction snapshots survive upgrade. Verified crosswalks or unique team/date/venue matches link providers. Ambiguities and contradictory results produce reviewable records before any correction. Research lines cannot activate selections.
  - Validation: Upgrade empty and populated databases. Exercise same-name teams, duplicate provider events, uncertain tips, nullable prices/times, and settled bets in migration and persistence fixtures.
  - Completion notes: The canonical historical schema and basketball identity resolution are ready for independent verification. Fixed demo seeding to use the database default for date precision and added regression coverage for retained score-conflict evidence. Local checks passed: 335 tests, offline Alembic upgrade and downgrade SQL generation, demo INSERT verification, and git diff --check. Docker socket access was denied, leaving the 334 PostgreSQL tests, deployment migration, worker restart, and readiness check unverified. Free-provider smoke checks remain outstanding. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/basketball_import.py, backend/app/historical_identity.py, backend/app/models.py, backend/app/routes.py, backend/app/schemas.py, backend/app/seed.py, backend/tests/test_agent_persistence.py, backend/tests/test_basketball_import.py, backend/tests/test_basketball_initialization.py, backend/tests/test_games_api.py, backend/tests/test_historical_identity.py, backend/tests/test_ingress_persistence.py, backend/tests/test_migrations.py, migrations/versions/0019_historical_data_foundation.py, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-01-005.*.

- [x] BE-02 — Bulk discovery and import
  - Status: complete
  - Scope (phase 1): Discover available hoopR season assets by dataset, prefer Parquet, stream bounded batches, use conditional downloads and validate hashes. Import identities and games before dependents. Route optional datasets through source-keyed payload records and preserve raw statistics and known availability times.
  - Dependencies: BE-01.
  - Acceptance criteria: Repeat imports preserve counts and IDs. Changed assets update only affected partitions. Earliest available seasons vary by dataset and use ending-year labels. Incomplete source data retains gaps.
  - Validation: Replay manifest and asset fixtures covering unchanged, changed, corrupt, sparse and interrupted imports. Compare stored rows, provenance and checkpoint before and after retry.
  - Completion notes: Implemented hoopR season discovery, Parquet-preferred downloads with CSV fallback, integrity checks, and resumable imports with atomic checkpoints. RDS-only assets are reported as unsupported. Local validation passed 330 tests, whitespace checks, and offline lock verification. Docker socket access and missing local dependencies left Parquet, PostgreSQL, and Ollama SDK checks to the runner. Live provider coverage and deployment readiness remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/hoopr_assets.py, backend/app/hoopr_import.py, backend/app/hoopr_records.py, backend/pyproject.toml, backend/tests/test_hoopr_import.py, backend/uv.lock, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-02-006.*.

- [x] BE-03 — CBBD adapter and shared admission
  - Status: complete
  - Scope (phase 2): Add optional CBBD_API_KEY and bounded, paginated schedule/results and enrichment reads. Split capped slices. Use one atomic monthly account budget across CFBD and CBBD callers, initially 900 calls with 150 protected for recurring refresh. Keep Odds admission independent.
  - Dependencies: BE-01.
  - Acceptance criteria: Concurrent backfills preserve the refresh reserve. Missing or blank keys skip dispatch and quota reservation. Rejection stops that provider. Temporary rate limits, exhaustion and transport failures have distinct safe reasons.
  - Validation: Mock HTTP and run admission tests at reserve and reset boundaries, including concurrent football/basketball requests, pagination, repeated auth errors and secret redaction.
  - Completion notes: Implemented paginated CBBD schedule reads, capped date-range reads for results and enrichment, and a shared 900-call monthly CFBD/CBBD budget with 150 calls protected for recurring refresh by default. Odds admission remains independent. Focused validation passed 69 tests, whitespace checks, and offline migration SQL generation. The full local suite passed 357 tests, with one existing Parquet test failing because pyarrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL checks, deployment migration, worker restart, and readiness verification pending. Free-provider checks remain outstanding. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/cbbd.py, backend/app/cfbd_import.py, backend/app/ingress.py, backend/app/models.py, backend/app/refresh_admission.py, backend/app/settings.py, backend/tests/test_cbbd.py, backend/tests/test_college_admission.py, migrations/versions/0020_shared_college_admission.py, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-03-007.*.

- [x] BE-04 — Weekly discovery, settlement and Games reads
  - Status: complete
  - Scope (phase 2): Extend basketball_import, refresh and the existing games routes. Union Pacific current week, next seven calendar days, previous seven days, missed dates since successful schedule refresh and unresolved older games. Resolve source dates across Eastern/Pacific boundaries. Commit CBBD results independently of Odds quote ingestion. Use audited result provenance for refresh and historical repairs.
  - Dependencies: BE-02, BE-03.
  - Acceptance criteria: GET /api/games accepts window=current and next_7_days. Both return the full schedule with date precision and existing market eligibility. POST /api/games/refresh keeps data_changed and reports schedule_results and odds separately in stage_outcomes, each with provider, outcome, reason, safe message and required_env when applicable. One provider can succeed when the other fails.
  - Validation: Exercise days 1–7, DST/week rollover, TBD/rescheduled/canceled games, previously unknown finals older than three days, repeat settlement and stable saved bets. Test absent, empty, whitespace and rejected keys singly and together, key restoration, independent partial commits and saved reads.
  - Completion notes: Implemented independent CBBD schedule and results refresh, audited score recovery, separate provider outcomes, and both Pacific Games windows with date precision and spread eligibility. Whitespace and 66 focused local tests passed. The broader local suite passed 360 tests and encountered one existing Parquet test failure because pyarrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL verification to the runner. Free-provider coverage and deployment readiness remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/basketball_import.py, backend/app/basketball_schedule.py, backend/app/historical_identity.py, backend/app/ingress.py, backend/app/refresh.py, backend/app/routes.py, backend/tests/test_basketball_refresh.py, backend/tests/test_weekly_basketball.py, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-04-008.*.

- [x] BE-05 — Durable historical sync and coverage API
  - Status: complete
  - Scope (phase 3): Implement §5 start, status, paginated errors, cancel and coverage routes. Start accepts league and request_id and returns the durable job ID. Coverage includes active/latest job IDs, last success, source quota and per-season counts/gaps. Use one active leased job per league in the existing worker, generation-fenced writes and atomic batch checkpoints. Work recent seasons first in dataset dependency order.
  - Dependencies: BE-02, BE-03, BE-04.
  - Acceptance criteria: Repeated starts attach to active work. Reclaimed and manually resumed jobs skip unchanged assets and recheck mutable seasons. Partial, quota-paused, failed and canceled runs retain progress. Keyless bulk work continues past a CBBD gap. Historical sync leaves Odds weekly attempts untouched.
  - Validation: Race two starts, interrupt before and after a commit, reclaim a lease, cancel mid-slice and retry with corrected credentials. Verify error pagination, unsupported league rejection, unknown coverage denominators and durable totals through the API.
  - Completion notes: Durable NCAA basketball historical sync and coverage are ready for independent verification. The API supports idempotent starts, status, paginated errors, cancellation, and per-season coverage. The worker uses generation-fenced leases and atomic checkpoints, continues public imports when CBBD is blocked, and preserves the Odds weekly attempt budget. Recent seasons are rechecked, and pending partitions remain visible after a pause. Whitespace checks and offline migration 0021 upgrade and downgrade SQL generation passed. The focused suite passed 24 tests and skipped 33 PostgreSQL cases. The broader local suite passed 361 tests and had one failure because PyArrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL verification to the runner. Free-provider smoke testing, deployment migration, worker restart, and readiness verification remain outstanding. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/basketball_schedule.py, backend/app/cbbd.py, backend/app/cbbd_history.py, backend/app/historical_api.py, backend/app/historical_identity.py, backend/app/historical_jobs.py, backend/app/historical_sync.py, backend/app/hoopr_assets.py, backend/app/hoopr_import.py, backend/app/ingress.py, backend/app/models.py, backend/app/refresh_admission.py, backend/app/routes.py, backend/app/run_worker.py, backend/tests/test_historical_sync.py, backend/tests/test_migrations.py, migrations/versions/0021_historical_sync_work.py, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-05-012.*.

- [x] BE-06 — Deterministic Elo replay and evaluation
  - Status: complete
  - Scope (phase 4): Implement §7 MOV updates and season carry in pure Python. Freeze eligible D-I finals and order by season and game time. For days with uncertain order compute updates from start-of-day ratings. Generate pregame features, then fit linear margin and normal residual calibration on chronological development data with an untouched later test period.
  - Dependencies: BE-01, BE-02.
  - Acceptance criteria: Neutral 2- and 20-point wins between equal teams transfer 5 and about 12.7 points. Integer lines retain push mass, half-lines have zero push, and confidence conditions on a decisive result. Report coverage, splits, sample sizes, MAE, win/ATS accuracy, Brier and calibration against win/loss Elo and market baselines. Use price/time provenance for ROI.
  - Validation: Test season boundaries, skipped unresolved games, same-day shuffle invariance, signed home lines, probability sums, missing prices and degenerate calibration. Perturb later scores and verify earlier predictions and fitted calibration stay fixed.
  - Completion notes: Implemented deterministic Division I Elo replay, chronological margin calibration, and holdout evaluation against win/loss Elo and market baselines. The split targets 60/20/20 and keeps Pacific game days together. Unknown venue flags use the configured home advantage and are counted in coverage. ROI requires paired prices and verified pregame timing. All 10 local Elo tests passed, whitespace checks passed, and the snapshot query compiled for PostgreSQL. The broader suite had 371 passes, 363 skips, and one failure because PyArrow was unavailable. Docker sandbox restrictions left disposable PostgreSQL verification to the runner. Free-provider coverage and deployment readiness remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/elo.py, backend/app/elo_data.py, backend/app/elo_evaluation.py, backend/tests/test_elo.py, progress/13_1_historical_data_foundation_elo/backend/plan.md, ralph/historical-elo-backend.progress.json. Logs: .git/ralph/9465febffa03e98f/BE-06-013.*.

- [ ] BE-07 — Manual training and immutable versions
  - Status: not_started
  - Scope (phase 4): Seed one shared elo strategy with zero trained versions. Add POST /api/strategies/{id}/training with league, request_id, start season, K, home advantage and carry, plus GET /api/strategies/{id}/training/{job_id}. Use durable worker admission and freeze the input rows and cutoff at training start. Expose latest job ID/status and artifact summaries via strategy detail and existing version reads.
  - Dependencies: BE-05, BE-06.
  - Acceptance criteria: Only successful training atomically publishes a numbered compatible version. Persist league, ratings, parameters, calibration, fingerprint, cutoff, code version, splits, coverage and metrics. Expose staleness against eligible changed results. Failed or duplicate jobs preserve the prior latest version.
  - Validation: Test seed replay, insufficient data, input changes during training, concurrent requests and failed publication. Reproduce predictions from an older artifact after retraining.
  - Completion notes: Pending implementation and validation.

- [ ] BE-08 — Pinned execution through the existing worker
  - Status: not_started
  - Scope (phase 4): Extend strategy schemas, run admission, predictors and durable worker dispatch for elo. Validate the pinned version belongs to the chosen strategy and basketball league. Use saved model parameters and the accepted pregame spread to select the side with highest conditional cover probability. Persist normal prediction, quote, bet and version provenance.
  - Dependencies: BE-07, BE-04.
  - Acceptance criteria: Untrained or incompatible selections are rejected server-side. A saved model executes locally without provider credentials. Run detail identifies the exact chosen version after a newer one publishes.
  - Validation: Exercise create → execute → settle for an older pinned version, missing team ratings and ineligible markets. Run regression suites for Random, both Agent profiles, evaluation and worker retries.
  - Completion notes: Pending implementation and validation.

- [ ] BE-09 — Operational evidence and release verification
  - Status: not_started
  - Scope (phase 4): Emit historical_sync_started/result and elo_training_started/result at actual worker start and durable outcome, respectively. Pair by job ID, include league and safe status, measure elapsed milliseconds for observed results. Use the repository Monitor contract. Update README and blank CBBD_API_KEY in .env.example using §9.
  - Dependencies: BE-05, BE-08 and FE-05 for browser evidence.
  - Acceptance criteria: Provide Monitor panel additions for starts, outcomes and mean known duration, fictional events, counting semantics and compatibility status per AGENTS.md. Existing setup can load optional keys safely. Report actual free-provider coverage and gaps, small sync counts, trained artifact and saved run ID.
  - Validation: Assert final handler lines via test_monitor.py and affected worker/predictor boundaries. Run backend suites and migration workflow with worker stopped, restart same Compose project/env, check /api/ready. With free credentials smoke-test a real seven-day window and small sync, then train and run locally with FE-05. Record unavailable credentials or coverage explicitly.
  - Completion notes: Pending implementation and validation.

## Loop log

- 2026-12-30 — Planning only. Completed task IDs: none. Checked design coverage, existing entry points and cross-area dependencies. Implementation validation is pending. Planning blockers: none. Next: BE-01.

### 2026-12-30 23:24 PST — BE-01 Ralph execution

- Completed tasks: BE-01.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: The canonical historical schema and basketball identity resolution are ready for independent verification. Fixed demo seeding to use the database default for date precision and added regression coverage for retained score-conflict evidence. Local checks passed: 335 tests, offline Alembic upgrade and downgrade SQL generation, demo INSERT verification, and git diff --check. Docker socket access was denied, leaving the 334 PostgreSQL tests, deployment migration, worker restart, and readiness check unverified. Free-provider smoke checks remain outstanding.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-30 23:38 PST — BE-02 Ralph execution

- Completed tasks: BE-02.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Implemented hoopR season discovery, Parquet-preferred downloads with CSV fallback, integrity checks, and resumable imports with atomic checkpoints. RDS-only assets are reported as unsupported. Local validation passed 330 tests, whitespace checks, and offline lock verification. Docker socket access and missing local dependencies left Parquet, PostgreSQL, and Ollama SDK checks to the runner. Live provider coverage and deployment readiness remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-30 23:50 PST — BE-03 Ralph execution

- Completed tasks: BE-03.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Implemented paginated CBBD schedule reads, capped date-range reads for results and enrichment, and a shared 900-call monthly CFBD/CBBD budget with 150 calls protected for recurring refresh by default. Odds admission remains independent. Focused validation passed 69 tests, whitespace checks, and offline migration SQL generation. The full local suite passed 357 tests, with one existing Parquet test failing because pyarrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL checks, deployment migration, worker restart, and readiness verification pending. Free-provider checks remain outstanding.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 00:02 PST — BE-04 Ralph execution

- Completed tasks: BE-04.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Implemented independent CBBD schedule and results refresh, audited score recovery, separate provider outcomes, and both Pacific Games windows with date precision and spread eligibility. Whitespace and 66 focused local tests passed. The broader local suite passed 360 tests and encountered one existing Parquet test failure because pyarrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL verification to the runner. Free-provider coverage and deployment readiness remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 14:55 PST — BE-05 Ralph execution

- Completed tasks: BE-05.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Durable NCAA basketball historical sync and coverage are ready for independent verification. The API supports idempotent starts, status, paginated errors, cancellation, and per-season coverage. The worker uses generation-fenced leases and atomic checkpoints, continues public imports when CBBD is blocked, and preserves the Odds weekly attempt budget. Recent seasons are rechecked, and pending partitions remain visible after a pause. Whitespace checks and offline migration 0021 upgrade and downgrade SQL generation passed. The focused suite passed 24 tests and skipped 33 PostgreSQL cases. The broader local suite passed 361 tests and had one failure because PyArrow was unavailable. Docker socket access was denied, leaving disposable PostgreSQL verification to the runner. Free-provider smoke testing, deployment migration, worker restart, and readiness verification remain outstanding.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 15:06 PST — BE-06 Ralph execution

- Completed tasks: BE-06.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Implemented deterministic Division I Elo replay, chronological margin calibration, and holdout evaluation against win/loss Elo and market baselines. The split targets 60/20/20 and keeps Pacific game days together. Unknown venue flags use the configured home advantage and are counted in coverage. ROI requires paired prices and verified pregame timing. All 10 local Elo tests passed, whitespace checks passed, and the snapshot query compiled for PostgreSQL. The broader suite had 371 passes, 363 skips, and one failure because PyArrow was unavailable. Docker sandbox restrictions left disposable PostgreSQL verification to the runner. Free-provider coverage and deployment readiness remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
