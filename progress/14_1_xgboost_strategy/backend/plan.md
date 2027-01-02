# Design 14 — XGBoost backend

Area status: `in_progress`

Deliver a locally trained NCAA basketball spread strategy with immutable model versions. Follow [Design 14](../../../design/14_xgboost_strategy.html), the [historical data and Elo foundation](../../../design/13_historical_data_foundation_elo.html) labeled Design 12 in its header, and the [dark UI design](../../../design/10_dark_ui_refresh.html).

## Task checklist

- [x] BE-01 — Register strategy and durable storage
  - Status: complete
  - Scope: Pin CPU XGBoost, seed untrained XGBoost, extend existing statistical jobs and versions, and mount shared durable artifact storage.
  - Dependencies: None.
  - Acceptance criteria: Migrations preserve existing data and both services read durable artifacts after restart.
  - Validation: Schema, seed and startup tests.
  - Completion notes: XGBoost registration and shared durable artifact storage are ready for independent verification. Updated the regression tests to require the seeded, untrained XGBoost strategy and the existing Games API team ID fields. Whitespace check passed. Focused local tests reported 4 passed and 10 skipped. The sandbox denied Docker socket access, so disposable PostgreSQL, the CPU artifact restart test, and worker rollout remain unverified here. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: README.md, backend/Dockerfile, backend/app/elo_training.py, backend/app/elo_training_api.py, backend/app/model_artifacts.py, backend/app/models.py, backend/app/runs.py, backend/app/schemas.py, backend/app/seed_strategy.py, backend/app/settings.py, backend/app/strategy_versions.py, backend/tests/test_basketball_initialization.py, backend/tests/test_games_api.py, backend/tests/test_xgboost_storage.py, docker-compose.yml, migrations/versions/0027_xgboost_storage.py, progress/14_1_xgboost_strategy/backend/plan.md, ralph/xgboost-backend.progress.json. Logs: .git/ralph/4295d83edd753268/BE-01-002.*.

- [x] BE-02 — Build chronological features
  - Status: complete
  - Scope: Reuse verified D-I games and Elo replay. Share rating, form, box score, rest and venue features between fit and inference. Use only results and stats available before tipoff. Freeze ordered schema and use NaN for missing optional values.
  - Dependencies: BE-01.
  - Acceptance criteria: No future or same-day leakage. Unknown identity or tip prevents prediction. All-missing columns are dropped using fit data only.
  - Validation: Exercise feature alignment, late data, neutral courts and deterministic replay.
  - Completion notes: Implemented shared chronological XGBoost features for training and inference. Untimed historical finals enter history on the next Pacific calendar day, and known later availability delays their use. Missing optional values remain NaN, column selection uses fit rows only, and prediction requires verified team identities and an exact tip. Focused tests reported 21 passed and 2 PostgreSQL skips. Whitespace and PostgreSQL query compilation checks passed. Docker socket access was denied, so the runner will verify the database path independently. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/elo_data.py, backend/app/xgboost_data.py, backend/app/xgboost_features.py, backend/tests/test_xgboost_features.py, progress/14_1_xgboost_strategy/backend/plan.md, ralph/xgboost-backend.progress.json. Logs: .git/ralph/4295d83edd753268/BE-02-003.*.

- [x] BE-03 — Train and publish versions
  - Status: complete
  - Scope: Reuse manual job lifecycle. Reserve latest 15% by date, then tune 20 seeded configurations on three expanding folds using MAE and early stopping. Cap at 1,000 trees, eight threads and 30 minutes. Refit pre-test, evaluate once, and calibrate with out-of-fold residuals. Atomically write native UBJSON and publish checksum, schema, cutoff, package, seed, settings, split counts and metrics.
  - Dependencies: BE-02.
  - Acceptance criteria: Failed or canceled jobs preserve latest. Concurrent jobs coalesce. Insufficient data returns an actionable failure.
  - Validation: Test data isolation, time limits, concurrency, cancellation, omission of optional features and artifact write failure.
  - Completion notes: Fixed cancellation responses to return the persisted timestamp and fixed XGBoost publication to save the version reference and completed status together. Whitespace checks passed. Focused tests reported 14 passed and 12 skipped. Docker socket access was denied, so the runner will verify the PostgreSQL paths independently. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/elo_training.py, backend/app/elo_training_api.py, backend/app/model_artifacts.py, backend/app/routes.py, backend/app/run_worker.py, backend/app/schemas.py, backend/app/xgboost_features.py, backend/app/xgboost_fit.py, backend/app/xgboost_training.py, backend/tests/test_xgboost_storage.py, backend/tests/test_xgboost_training.py, progress/14_1_xgboost_strategy/backend/plan.md, ralph/xgboost-backend.progress.json. Logs: .git/ralph/4295d83edd753268/BE-03-005.*.

- [x] BE-04 — Execute pinned predictions
  - Status: complete
  - Scope: Load the exact artifact with checksum verification. Pick by signed home margin plus home spread. Compute confidence from empirical residuals conditional on a decisive outcome. Persist outputs and version through the existing worker and settlement contracts.
  - Dependencies: BE-03.
  - Acceptance criteria: Explicit skips for missing odds, exact tie, missing inputs or artifact, and insufficient calibration. Older pins work after restart.
  - Validation: Test signed spreads, pinned version replay and settlement. Extend the disposable live browser fixture for CPU XGBoost.
  - Completion notes: Updated the pinned XGBoost regression test to verify all four evaluation rows, including the three skips, and confirm the sole saved prediction settled as won. Whitespace checks passed. Focused tests reported 13 passed and 1 PostgreSQL skip. Docker socket access was denied, so disposable PostgreSQL verification and local worker rollout remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed. Files: backend/app/model_artifacts.py, backend/app/models.py, backend/app/predictors.py, backend/app/run_worker.py, backend/app/runs.py, backend/app/schemas.py, backend/app/strategies.py, backend/app/xgboost_predictor.py, backend/tests/test_xgboost_predictions.py, frontend/tests/support/live_backend.py, migrations/versions/0028_xgboost_run_skips.py, progress/14_1_xgboost_strategy/backend/plan.md, ralph/xgboost-backend.progress.json. Logs: .git/ralph/4295d83edd753268/BE-04-007.*.

- [ ] BE-05 — Verify release and telemetry
  - Status: not_started
  - Scope: Emit safe Monitor training start and outcome events with duration in milliseconds and coverage/missingness counts. Verify migration rollout and local readiness. Prepare the dashboard handoff per AGENTS.md.
  - Dependencies: BE-04.
  - Acceptance criteria: Local CPU build, migration and restart work. Observed starts and outcomes are counted separately.
  - Validation: Run backend suites and final Monitor handler and worker tests plus local artifact restart smoke.
  - Completion notes: Pending implementation and validation.

## Loop log

- 2027-01-01 — Planning complete. Completed task IDs: none. Implementation validation pending. Blockers: none. Next: BE-01.

### 2027-01-01 23:16 PST — BE-01 Ralph execution

- Completed tasks: BE-01.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: XGBoost registration and shared durable artifact storage are ready for independent verification. Updated the regression tests to require the seeded, untrained XGBoost strategy and the existing Games API team ID fields. Whitespace check passed. Focused local tests reported 4 passed and 10 skipped. The sandbox denied Docker socket access, so disposable PostgreSQL, the CPU artifact restart test, and worker rollout remain unverified here.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2027-01-01 23:21 PST — BE-02 Ralph execution

- Completed tasks: BE-02.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Implemented shared chronological XGBoost features for training and inference. Untimed historical finals enter history on the next Pacific calendar day, and known later availability delays their use. Missing optional values remain NaN, column selection uses fit rows only, and prediction requires verified team identities and an exact tip. Focused tests reported 21 passed and 2 PostgreSQL skips. Whitespace and PostgreSQL query compilation checks passed. Docker socket access was denied, so the runner will verify the database path independently.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2027-01-01 23:31 PST — BE-03 Ralph execution

- Completed tasks: BE-03.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Fixed cancellation responses to return the persisted timestamp and fixed XGBoost publication to save the version reference and completed status together. Whitespace checks passed. Focused tests reported 14 passed and 12 skipped. Docker socket access was denied, so the runner will verify the PostgreSQL paths independently.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2027-01-01 23:41 PST — BE-04 Ralph execution

- Completed tasks: BE-04.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Backend regression suite with disposable PostgreSQL passed.
- Completion notes: Updated the pinned XGBoost regression test to verify all four evaluation rows, including the three skips, and confirm the sole saved prediction settled as won. Whitespace checks passed. Focused tests reported 13 passed and 1 PostgreSQL skip. Docker socket access was denied, so disposable PostgreSQL verification and local worker rollout remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
