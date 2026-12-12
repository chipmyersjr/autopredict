# NCAA basketball ingress — backend plan

Area status: `in_progress`

## Objective

Add basketball discovery, spread and score ingestion to the existing simulator and preserve the football pipeline. Follow [Design 8](../../../design/8_1_ncaa_basketball_ingress.html), [existing ingress](../../../design/3_game_info_ingress.html) and [shared strategies](../../../design/4_shared_strategies.html).

## Tasks

- [x] BE-01 — Migrate existing ingress data
  - Status: complete
  - Scope: Update models and Alembic migration. Backfill games, provider links and refresh runs to ncaaf. Constrain league to ncaaf/ncaab, allow null game week, index (league, start_time), make (id, league) a game key and enforce the composite game FK and (provider, league, external_id) link uniqueness. Permit zero estimated reservation cost.
  - Dependencies: None.
  - Acceptance criteria: Existing IDs, quote snapshots, runs and shared accounting survive upgrade. Downgrade refuses destructive conversion when basketball data exists.
  - Validation: Exercise a populated football upgrade, constraint violations, football-only downgrade and basketball downgrade guard.
  - Completion notes: Fixed the football demo-loader regression: unset league now uses the ncaaf default. Added a persistence assertion. Whitespace passed; focused checks: 5 passed, 66 PostgreSQL checks skipped. Docker access denied; full local suite also lacks ollama. Ready for runner verification. No Git or progress changes made. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/models.py, backend/app/seed.py, backend/tests/test_ingress_persistence.py, backend/tests/test_seed.py, backend/tests/test_settlement_persistence.py, migrations/versions/0016_ncaa_basketball_ingress.py, progress/8_1_ncaa_basketball_ingress/backend/plan.md, ralph/ncaa-basketball-backend.progress.json. Logs: .git/ralph/dfee48701057c620/BE-01-002.*. BE-06 remains open for the setup lead to run the credentialed provider smoke test and record evidence.

- [x] BE-02 — Normalize basketball provider events
  - Status: complete
  - Scope: Add a basketball importer using the existing Odds API key. Upsert events and eligible odds rows by provider event ID. Apply Monday–Sunday Pacific boundaries locally, set week null and use season ending year with July 1 rollover.
  - Dependencies: BE-01.
  - Acceptance criteria: Games without odds persist. Replays and same-ID reschedules preserve identity. Conflicting participants are quarantined. Missing events do not cancel games.
  - Validation: Fixture-test duplicate responses, conflicting teams, odds-only discovery, reschedules and Pacific week/season boundaries.
  - Completion notes: Implemented basketball event normalization and identity-preserving upserts with Pacific week/season boundaries, conflict quarantine, and fixture coverage. Scoped football lookups against cross-league collisions. Focused checks: 39 passed, 50 PostgreSQL tests skipped; whitespace passed. Docker unavailable; runner verification required. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/basketball_import.py, backend/app/odds_import.py, backend/tests/test_basketball_import.py. Logs: .git/ralph/dfee48701057c620/BE-02-003.*. BE-06 remains open for the setup lead to run the credentialed provider smoke test and record evidence.

- [x] BE-03 — Persist spread and result updates
  - Status: complete
  - Scope: Reuse paired-book selection, quote history and result-change logging. Accept explicit completed scores for known games, including previous-week games. Activate paired spreads only for future scheduled games.
  - Dependencies: BE-02.
  - Acceptance criteria: Successful odds snapshots deactivate unavailable quotes within basketball scope. Failed fetches preserve saved data. Incomplete or missing scores leave games and bets unresolved until confirmed results and manual settlement.
  - Validation: Test malformed pairs, bookmaker changes, repeated finals, corrected scores, previous-week results, missing finals and football quote isolation.
  - Completion notes: Implemented basketball spread persistence using shared quote handling and explicit final-score updates with result-change audits. Added controlled regression coverage. Checks: 109 passed, 64 PostgreSQL tests skipped; whitespace passed. Docker access denied, so disposable PostgreSQL verification remains for the runner. Protected files and Git state were left untouched. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/basketball_import.py, backend/app/odds_import.py, backend/tests/test_basketball_import.py, progress/8_1_ncaa_basketball_ingress/backend/plan.md, ralph/ncaa-basketball-backend.progress.json. Logs: .git/ralph/dfee48701057c620/BE-03-004.*. BE-06 remains open for the setup lead to run the credentialed provider smoke test and record evidence.

- [x] BE-04 — Dispatch through shared refresh admission
  - Status: complete
  - Scope: Extend POST /games/refresh with optional league defaulting to ncaaf. Dispatch football through its existing pipeline. For ncaab call /v4/sports/basketball_ncaab events, scores (daysFrom=3) and odds (us, spreads, decimal). Reserve 0/2/1 estimated credits respectively and reconcile actual costs.
  - Dependencies: BE-03.
  - Acceptance criteria: Return league, stage outcomes and existing status/limits. Both leagues share 20 weekly attempts, two Sunday reserve attempts, 60-second cooldown, 45-second deadline and 450-credit ceiling. Invalid leagues dispatch nothing.
  - Validation: Test concurrent cross-league admission, zero-cost audit, quota headers, timeout and partial failure with a fake transport.
  - Completion notes: Implemented league-aware refresh dispatch through shared admission, basketball stages with 0/2/1 estimated credits, quota reconciliation, and league/stage response fields. Added controlled regression tests. Local checks: 43 passed, 53 PostgreSQL tests skipped; whitespace and compilation passed. Docker access denied; runner verification required. Protected files and Git state left untouched. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/basketball_import.py, backend/app/ingress.py, backend/app/main.py, backend/app/refresh.py, backend/app/refresh_admission.py, backend/app/routes.py, backend/app/schemas.py, backend/tests/test_basketball_refresh.py, backend/tests/test_ingress_api.py, progress/8_1_ncaa_basketball_ingress/backend/plan.md, ralph/ncaa-basketball-backend.progress.json. Logs: .git/ralph/dfee48701057c620/BE-04-005.*. BE-06 remains open for the setup lead to run the credentialed provider smoke test and record evidence.

- [x] BE-05 — Scope reads, simulation and reporting
  - Status: complete
  - Scope: Extend GET /games, /runs and /dashboard with validated league defaulting to football. Preserve current-window and stored-history reads. Expose game league, nullable week and result availability. Derive run league from associated games at creation and on detail reads.
  - Dependencies: BE-01 through BE-04.
  - Acceptance criteria: Mixed runs are rejected before persistence. Both leagues use existing strategies and versions. Dashboard totals and evaluation use only selected-league runs. Detail reads and manual settlement use stored lines and confirmed scores without provider calls.
  - Validation: API-test omitted, valid and invalid leagues, mixed selections, and two leagues sharing one strategy. Exercise basketball run creation and settlement plus football regressions.
  - Completion notes: Implemented league-scoped games, runs, dashboard and evaluation; exposed league, nullable week and result availability; rejected mixed runs before persistence. Added basketball execution and settlement regression coverage. Local checks: 92 passed, whitespace/syntax/ORM checks passed. PostgreSQL tests require runner verification; Docker access denied. No protected files or Git operations changed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed. Files: backend/app/dashboard.py, backend/app/models.py, backend/app/routes.py, backend/app/runs.py, backend/app/schemas.py, backend/tests/test_games_api.py, backend/tests/test_league_reads.py, progress/8_1_ncaa_basketball_ingress/backend/plan.md, ralph/ncaa-basketball-backend.progress.json. Logs: .git/ralph/dfee48701057c620/BE-05-006.*. BE-06 remains open for the setup lead to run the credentialed provider smoke test and record evidence.

- [ ] BE-06 — Verify provider compatibility and regressions
  - Status: not_started
  - Scope: Run backend regression tests and one manual basketball refresh through normal admission with configured credentials. Record endpoint statuses, response shapes, costs, counts and saved-game reads without secrets.
  - Dependencies: BE-05.
  - Acceptance criteria: Football ingress, evaluation and settlement pass. Real responses fit importer assumptions. Document any unavailable live cases alongside fixture coverage. Backlog: historical score recovery via a secondary provider for finals outside the three-day window.
  - Validation: Run the backend suite, inspect the smoke refresh ledger and stage outcomes, and verify stored history for unresolved games.
  - Completion notes: Pending.

## Loop log

- 2026-12-12 — Planning only. Completed task IDs: none. Checked task scope against Design 8 and existing repository entry points. Implementation validation pending. No planning blockers. Start with BE-01.

### 2026-12-12 21:26 UTC — BE-01 Ralph execution

- Completed tasks: BE-01.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Fixed the football demo-loader regression: unset league now uses the ncaaf default. Added a persistence assertion. Whitespace passed; focused checks: 5 passed, 66 PostgreSQL checks skipped. Docker access denied; full local suite also lacks ollama. Ready for runner verification. No Git or progress changes made.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 21:30 UTC — BE-02 Ralph execution

- Completed tasks: BE-02.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Implemented basketball event normalization and identity-preserving upserts with Pacific week/season boundaries, conflict quarantine, and fixture coverage. Scoped football lookups against cross-league collisions. Focused checks: 39 passed, 50 PostgreSQL tests skipped; whitespace passed. Docker unavailable; runner verification required. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 21:34 UTC — BE-03 Ralph execution

- Completed tasks: BE-03.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Implemented basketball spread persistence using shared quote handling and explicit final-score updates with result-change audits. Added controlled regression coverage. Checks: 109 passed, 64 PostgreSQL tests skipped; whitespace passed. Docker access denied, so disposable PostgreSQL verification remains for the runner. Protected files and Git state were left untouched.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 21:40 UTC — BE-04 Ralph execution

- Completed tasks: BE-04.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Implemented league-aware refresh dispatch through shared admission, basketball stages with 0/2/1 estimated credits, quota reconciliation, and league/stage response fields. Added controlled regression tests. Local checks: 43 passed, 53 PostgreSQL tests skipped; whitespace and compilation passed. Docker access denied; runner verification required. Protected files and Git state left untouched.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 21:44 UTC — BE-05 Ralph execution

- Completed tasks: BE-05.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Backend regressions with disposable PostgreSQL databases passed.
- Completion notes: Implemented league-scoped games, runs, dashboard and evaluation; exposed league, nullable week and result availability; rejected mixed runs before persistence. Added basketball execution and settlement regression coverage. Local checks: 92 passed, whitespace/syntax/ORM checks passed. PostgreSQL tests require runner verification; Docker access denied. No protected files or Git operations changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
