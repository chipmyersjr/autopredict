# BasketballExpert — backend plan

Area status: `complete`

## Objective and authority

Add BasketballExpert to the existing agent engine with independent version history and basketball-specific initial guidance. Governing authority: [Design 9](../../../design/9_basketball_expert.html), retaining applicable [agent execution](../../../design/6_agent_strategy.html), [versioning, evaluation and reflection](../../../design/7_evaluation_rag_props_versioning_self_reflection.html), [shared strategies](../../../design/4_shared_strategies.html), and [basketball ingress](../../../design/8_1_ncaa_basketball_ingress.html) requirements.

## Implementation decisions and shared contracts

- Register only `FootballAnalysisExpert` and `BasketballExpert` as server-owned agent profile IDs. Agent identity config must contain exactly `profile`; preserve current random config rules.
- Reserve `40000000-0000-4000-8000-000000000003` as `BASKETBALL_STRATEGY_ID`; retain the football ID and its shared Brave budget lock anchor.
- Extend `baseline_config(kind, model)` with an optional registered profile argument defaulting to football for existing callers. Baseline creation must read each Strategy's config and pass its profile explicitly. Use Design 9 section 03 for the six basketball prompt sections and keep the Markdown legacy profile consistent with that guidance. Shared numerical defaults, generic reflection prompt and contract revisions remain unchanged.
- Add the next Alembic revision after the current head (Design 9 baseline: 0016), changing only `ck_strategies_config`. Refuse downgrade before changing the constraint when BasketballExpert identities remain; do not delete data or rewrite config.
- Existing strategy list, creation, configurations, versions, runs, evaluation and reflection endpoints retain their shapes. Frontend widens its profile literal union; no new endpoints or league restrictions. Newly created basketball identities obtain their V1 through the existing ORM hook.
- Versioned predictions assemble exclusively from the pinned six prompt sections; legacy predictions resolve the registered Markdown profile. Runtime safety, supplied selection validation, saved quotes and the decisive-spread probability contract remain authoritative.
- Standard initialization remains migration followed by explicit strategy seeding. Seed all three identities, keep the football quota anchor available, and never replace existing identity records or published versions.

## Tasks

- [x] BE-01 — Register basketball profile and expand identity validation
  - Status: complete
  - Scope: Add `backend/app/agent_profiles/BasketballExpert.md`, register its ID, and update schemas, ORM constraint and the forward migration for the exact two-profile allowlist.
  - Dependencies: None.
  - Acceptance criteria: Both profiles pass API and database validation; unknown IDs, path-like IDs and extra config keys fail. Random config behavior is unchanged. Fresh and existing databases upgrade; unsafe downgrade fails without modifying retained data.
  - Validation: Extend profile, strategy and PostgreSQL migration tests, including downgrade refusal and a safe downgrade after basketball identities are absent.
  - Completion notes: BE-01 implementation reviewed; fixed the ingress downgrade regression to assert preservation of the starting migration revision. Whitespace check passes. Docker access is denied and local pytest is unavailable, so regression execution remains with the runner. No progress files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/agent_profiles/BasketballExpert.md, backend/app/agent_profiles/__init__.py, backend/app/models.py, backend/app/schemas.py, backend/tests/test_agent_persistence.py, backend/tests/test_agent_services.py, backend/tests/test_ingress_persistence.py, migrations/versions/0017_basketball_expert.py, progress/9_1_basketball_expert/backend/plan.md, ralph/basketball-expert-backend.progress.json. Logs: .git/ralph/003d7d50df3ba93f/BE-01-002.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] BE-02 — Create profile-aware immutable V1 snapshots
  - Status: complete
  - Scope: Update `strategy_versions.py` baseline resolution and its use by the ORM insert hook. Add explicit basketball seeding to `seed_strategy.py` and its standard CLI entry point using the reserved ID.
  - Dependencies: BE-01.
  - Acceptance criteria: Seed twice yields one BasketballExpert identity and one V1. V1 uses the six Design 9 sections, configured prediction/reflection model, temperatures 0.2, three searches per game, derived run limit, ten iterations and minimum confidence zero. API-created basketball agents receive matching defaults. Football defaults, random defaults and published/historical snapshots remain unchanged across reseeding, including after publishing V2.
  - Validation: Extend seed and strategy-version tests for direct seed, ORM/API creation, configured model propagation, historical migration compatibility and idempotency before/after publication.
  - Completion notes: Implemented profile-aware immutable V1 defaults and idempotent BasketballExpert CLI seeding. Added snapshot, model propagation, API/ORM creation, and reseeding regression coverage. Syntax and whitespace checks pass; Docker access denied and local pytest unavailable, so runtime verification remains with the runner. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/seed_strategy.py, backend/app/strategy_versions.py, backend/tests/test_strategy_versions.py, progress/9_1_basketball_expert/backend/plan.md, ralph/basketball-expert-backend.progress.json. Logs: .git/ralph/003d7d50df3ba93f/BE-02-003.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] BE-03 — Execute basketball through pinned and legacy agent paths
  - Status: complete
  - Scope: Update predictor construction so versioned runs never load a Markdown profile, while unversioned runs resolve their registered identity. Reuse the worker, provider adapters and persisted forecast contract.
  - Dependencies: BE-02.
  - Acceptance criteria: Mocked versioned basketball execution uses its pinned sections even after a later version is published; patching the profile loader to fail does not break versioned execution. Legacy basketball runs load the basketball profile. Supplied selection, confidence and concise reasoning persist with saved quote provenance; invalid output, retries and abstention retain existing behavior.
  - Validation: Extend predictor, forecast and durable worker tests with mocked Ollama/Brave responses; retain football, random and legacy regression coverage.
  - Completion notes: BE-03 implementation is ready for independent verification. Corrected the regression test to expect failed status after invalid predictions exhaust retries. Syntax and whitespace checks pass; Docker access was denied, so runtime tests remain with the runner. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/predictors.py, backend/tests/test_forecasts.py, backend/tests/test_predictors.py, progress/9_1_basketball_expert/backend/plan.md, ralph/basketball-expert-backend.progress.json. Logs: .git/ralph/003d7d50df3ba93f/BE-03-005.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] BE-04 — Verify strategy isolation and shared search accounting
  - Status: complete
  - Scope: Add PostgreSQL integration coverage for basketball publication, evaluation, reflection and cross-agent research accounting through existing services.
  - Dependencies: BE-03.
  - Acceptance criteria: Basketball versions, parent references, predictions, reflection evidence and evaluations remain scoped to its strategy ID. Cross-strategy references are rejected. Football and basketball reservations share the existing provider budget and lock, including concurrent admission at the cap; adding basketball creates no separate allowance. Settlement and Brier populations preserve existing contracts.
  - Validation: Extend strategy-version, reflection, evaluation, agent-persistence and worker integration tests using disposable PostgreSQL and controlled providers; verify no external credentials or paid calls are required.
  - Completion notes: Corrected the controlled Brave fixture to use SecretStr, resolving the reported failure. Existing integration coverage checks strategy isolation and shared search accounting. Syntax and whitespace checks pass. Docker access is denied; PostgreSQL regression execution remains with the runner. No progress files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/tests/test_basketball_isolation.py, progress/9_1_basketball_expert/backend/plan.md, ralph/basketball-expert-backend.progress.json. Logs: .git/ralph/003d7d50df3ba93f/BE-04-007.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] BE-05 — Validate upgrade and standard initialization end to end
  - Status: complete
  - Scope: Exercise fresh initialization and upgrade from the prior schema with retained football/random data; update existing operational documentation to identify the third seeded strategy and migration-then-seed procedure.
  - Dependencies: BE-04.
  - Acceptance criteria: Standard initialization exposes three strategies and basketball V1, reseeding preserves saved versions/runs, readiness recognizes the new head, and the frontend can consume existing APIs without new response fields. No new tables, providers or league mapping are introduced.
  - Validation: Run the backend regression suite with `RUN_POSTGRES_TESTS=1` in the configured backend environment and an isolated upgrade/seed smoke test. Record actual results and any environment limitations; mocked inference does not establish live model quality.
  - Completion notes: Fixed fresh initialization coverage to seed the required local user and verify reseeding preserves users, strategies and versions. Whitespace and syntax checks passed. Docker access is denied and local pytest is unavailable; PostgreSQL regressions await runner verification. No Git operations or protected-file edits performed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: README.md, backend/tests/test_basketball_initialization.py, progress/9_1_basketball_expert/backend/plan.md, ralph/basketball-expert-backend.progress.json. Logs: .git/ralph/003d7d50df3ba93f/BE-05-009.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

## Loop log

- 2026-12-12 — Planning only. Completed task IDs: none. Inspected Design 9 and supporting designs, current profile registry, seeding, baseline snapshots, validation, predictor dispatch, quota anchor and frontend consumers. Reviewed existing agent/basketball plans and test entry points. No implementation tests run. Blockers: none identified. Next: BE-01, then BE-02; frontend FE-01 can proceed against the documented profile union.

### 2026-12-12 23:53 UTC — BE-01 Ralph execution

- Completed tasks: BE-01.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: BE-01 implementation reviewed; fixed the ingress downgrade regression to assert preservation of the starting migration revision. Whitespace check passes. Docker access is denied and local pytest is unavailable, so regression execution remains with the runner. No progress files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 23:56 UTC — BE-02 Ralph execution

- Completed tasks: BE-02.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Implemented profile-aware immutable V1 defaults and idempotent BasketballExpert CLI seeding. Added snapshot, model propagation, API/ORM creation, and reseeding regression coverage. Syntax and whitespace checks pass; Docker access denied and local pytest unavailable, so runtime verification remains with the runner. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 00:02 UTC — BE-03 Ralph execution

- Completed tasks: BE-03.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: BE-03 implementation is ready for independent verification. Corrected the regression test to expect failed status after invalid predictions exhaust retries. Syntax and whitespace checks pass; Docker access was denied, so runtime tests remain with the runner. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 00:21 UTC — BE-04 Ralph execution

- Completed tasks: BE-04.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Corrected the controlled Brave fixture to use SecretStr, resolving the reported failure. Existing integration coverage checks strategy isolation and shared search accounting. Syntax and whitespace checks pass. Docker access is denied; PostgreSQL regression execution remains with the runner. No progress files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 00:26 UTC — BE-05 Ralph execution

- Completed tasks: BE-05.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Fixed fresh initialization coverage to seed the required local user and verify reseeding preserves users, strategies and versions. Whitespace and syntax checks passed. Docker access is denied and local pytest is unavailable; PostgreSQL regressions await runner verification. No Git operations or protected-file edits performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
