# Design 7, part 1 — Frontend

Area status: `complete`

## Objective

Let CHIP choose the exact strategy version for a simulation, inspect forecast accuracy alongside saved evidence, and approve individual prompt edits after reflection. Use [design 7 §§2–8](../../../design/7_evaluation_rag_props_versioning_self_reflection.html) and the [backend checklist and API contracts](../backend/plan.md). Extend the existing [strategy selection and Run views](../../../design/6_agent_strategy.html), preserving [simulation accounting](../../../design/1_mvp.html), [explicit refresh](../../../design/3_game_info_ingress.html) and [shared strategies](../../../design/4_shared_strategies.html).

## Implementation checklist

- [x] FE-01 — Add Strategies navigation, editor and version history
  - Status: complete
  - Scope: Add #/strategies in App.tsx. Extend api/strategies.ts for immutable history, latest metadata and full-config saves. Show version number, description, forecast count and Brier when available. Provide a draft editor for all design §3 prediction properties, the six ordered analytical sections and the separate reflection settings.
  - Dependencies: BE-02 for editing, BE-07 for metrics.
  - Acceptance criteria: Create a described version or copy a historical snapshot into a new draft. Random only exposes applicable fields. Preserve typed edits on a 409 and show the new latest version for review. Distinguish blank derived run budget from explicit zero. Description required after trimming, at most 250 characters. Discard restores the selected saved snapshot.
  - Validation: Browser-test validation, save/discard, stale saves, historical copy, descriptions, Random, load failures and keyboard navigation.
  - Completion notes: Fixed prompt textarea label associations causing the three reported browser failures. Added exact accessible-name assertions for all six analytical sections and the reflection prompt. Whitespace check passes. Build and browser checks require the runner because local Node is unavailable and Docker access is denied. No progress or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/App.tsx, frontend/src/api/strategies.ts, frontend/src/pages/StrategiesPage.tsx, frontend/src/styles.css, frontend/tests/strategies-live.spec.ts, frontend/tests/strategy-manager.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-01-003.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-02 — Pin versions in Games and show provenance in Runs
  - Status: complete
  - Scope: Extend GamesPage, DryRunForm and creation-intent recovery to select a strategy then its version. Preselect latest, show number/description and effective settings before finalization, submit strategy_version_id and retain it on uncertain-delivery replay. Show version labels in Run history and detail.
  - Dependencies: BE-02.
  - Acceptance criteria: Changing strategy clears an incompatible version. Late version responses cannot replace the current choice. Historical Runs with a null pin show Legacy / unknown. Creating a newer version cannot silently change the confirmed selection.
  - Validation: Browser-test historical/default selection, strategy switch, new latest during finalization, replay and legacy history.
  - Completion notes: Fixed both test handlers causing the six reported version-request regressions. Existing FE-02 implementation is ready for independent verification. Whitespace check passes; build/browser checks require the runner because Node is unavailable and Docker access is denied. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/runs.ts, frontend/src/components/DryRunForm.tsx, frontend/src/components/VersionSettings.tsx, frontend/src/pages/GamesPage.tsx, frontend/src/pages/RunsPage.tsx, frontend/tests/games.spec.ts, frontend/tests/guided-creation.spec.ts, frontend/tests/imported-spreads.spec.ts, frontend/tests/refresh.spec.ts, frontend/tests/runs-live.spec.ts, frontend/tests/runs.spec.ts, frontend/tests/strategies.spec.ts, frontend/tests/support/version-fixture.ts, frontend/tests/version-pinning.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-02-005.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-03 — Show forecast outcomes and evidence on Run detail
  - Status: complete
  - Scope: Extend RunsPage and api/runs.ts with evaluation and paginated game/forecast rows. Show accepted, abstained and failed states separately from unresolved/settled outcomes. Expand saved reasoning, selection/team, spread, confidence, settlement evidence and ordered search history, including failed-game traces and previous attempts.
  - Dependencies: FE-02, BE-07.
  - Acceptance criteria: Alongside execution progress and Saved Bets, render forecast versus executed populations, win percentage, Brier, coverage, calibration and search diagnostics from the API. Label legacy probability meaning, incomplete evidence and missing confidence. A valid abstention remains visible with zero stake exposure. Render saved external evidence as untrusted text. Failed trace loading can be retried independently.
  - Validation: Test accepted/abstained/failed/unresolved and all-abstained Runs, interruption, trace pagination, missing legacy history, inaccessible IDs and reopening a Run.
  - Completion notes: Implemented Run detail forecast evaluation, saved evidence, and paginated search history with independent retries. Added browser coverage. Whitespace check passes; build and browser verification await the runner because npm is unavailable and Docker access is denied. No protected-file edits or Git-state operations performed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/runs.ts, frontend/src/components/RunEvaluation.tsx, frontend/src/pages/RunsPage.tsx, frontend/src/styles.css, frontend/tests/run-evaluation.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-03-006.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-04 — Filter the dashboard and compare versions
  - Status: complete
  - Scope: Extend DashboardPage and api/dashboard.ts with version filtering under the strategy selector, including All versions and Legacy / unknown. Reuse the Run evaluation display for grouped metrics, calibration and research diagnostics. Show baseline and candidate results on fresh comparable games separately from overall version summaries.
  - Dependencies: BE-07, FE-03.
  - Acceptance criteria: Update financial charts, recent results and evaluation together. Show denominators, mean confidence, observed rate, per-bin gap, sparse counts below 30 and em dashes for unavailable rates. Show trace coverage, calls on failed games and zero-budget utilization. Label shared games as paired, disclose unmatched/sample counts and exclude reflected games from held-out comparison.
  - Validation: Test quick filter changes and stale responses, mismatched versions, mixed contracts, empty bins, 100% confidence, unequal populations, and unchanged financial totals for All versions.
  - Completion notes: Implemented dashboard version filters, shared evaluation metrics, and paired version comparison with reflected-source exclusion. Added browser regression coverage. Whitespace check passes; build and browser verification await the runner because Node is unavailable and Docker access is denied. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/dashboard.ts, frontend/src/components/RunEvaluation.tsx, frontend/src/components/VersionComparison.tsx, frontend/src/pages/DashboardPage.tsx, frontend/tests/dashboard.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-04-007.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-05 — Launch and revisit a reflection
  - Status: complete
  - Scope: Add a Reflections view in Strategy Manager. Select a completed Run showing its version description and settled eligible count. Display independent reflection settings from its review base. Submit an idempotent job, poll status while open, and restore a job from history after navigation.
  - Dependencies: FE-01, BE-08.
  - Acceptance criteria: Show selected-run and cumulative counts separately. Display a prominent warning below 30 eligible predictions and allow the reviewer to proceed. Zero eligible evidence yields an understandable empty finding. Render queued, running, failed/retry and completed states. Simply viewing a job never launches another.
  - Validation: Test counts 0/29/30, repeated submit, stale responses, reopen during processing, unavailable evidence and failed job recovery.
  - Completion notes: Implemented reflection launch/history, idempotent replay, status polling, sample warnings, and evidence retry. Added browser coverage for counts 0/29/30, navigation, stale responses, and failure recovery. Whitespace passes; build/browser checks await runner because Docker access is denied. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/reflections.ts, frontend/src/components/Reflections.tsx, frontend/src/pages/StrategiesPage.tsx, frontend/tests/reflections.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-05-011.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-06 — Review evidence and approve individual sections
  - Status: complete
  - Scope: Show findings grouped by research efficiency, evidence interpretation, confidence calibration and reasoning themes. Expose linked saved evidence, theme aliases/excerpts, signed and weighted counts, conflicts, uncertainty and per-forecast Brier where available. Provide a section diff with accept, edit and reject controls, plus whole-candidate rejection.
  - Dependencies: FE-05, BE-09.
  - Acceptance criteria: A reviewer can publish only selected edits with a required description and at least one real change. Show the resulting version and reflection provenance. Show rejected or no-change findings when revisiting. On stale source or latest version, preserve the review for comparison and launch a fresh candidate before approval.
  - Validation: Test partial approval, edited replacement, no change, missing description, stale evidence, replay and rejection. Check keyboard operation and narrow screens.
  - Completion notes: Fixed the ambiguous partial-approval test locator and added explicit checks that the unselected confidence proposal remains intact. Whitespace check passes. Build/browser verification requires the runner: Node/npm are unavailable and Docker access is denied. No protected files or Git state changed in this attempt. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/reflections.ts, frontend/src/components/ReflectionReview.tsx, frontend/src/components/Reflections.tsx, frontend/src/styles.css, frontend/tests/reflections.spec.ts, progress/7_1_evaluation_and_reflection/front_end/plan.md, ralph/evaluation-frontend.progress.json. Logs: .git/ralph/24211c8fbf1e9cba/FE-06-013.*. Automated checks use controlled model/search responses and disposable databases. Live provider compatibility and retention terms require separate verification.
- [x] FE-07 — Verify version-to-reflection flow end to end
  - Status: complete
  - Scope: Use the existing Playwright disposable-backend harness with the BE-10 deterministic fixture. Drive the real APIs from the UI, from creating a labeled version through approving a successor and comparing fresh simulated outcomes.
  - Dependencies: FE-01 through FE-06, BE-10.
  - Acceptance criteria: Reopening the original Run shows its original version, accepted Bet, abstained forecast and saved research. New Runs can select the successor. Dashboard and detail agree for identical populations. All views have loading, empty, failure and retry handling appropriate to their actions.
  - Validation: Run the frontend production build and Playwright suite, including the complete workflow at desktop and narrow widths without provider credentials.
  - Completion notes: Completed outside Ralph during the course correction. Full isolated real-API browser suite passed 180 tests, including FE-07 at 390 and 1440 pixels. Controlled model/provider transports exercised publication, accepted and abstained forecasts, settlement, reflection, selective approval and fresh comparison. Retained-deployment smoke passed at both widths. Earlier Ralph records retain their original verification history.

## Loop log

- 2026-11-29 — Planning only. Checked design 7 against the hash-routed Games, Runs and Dashboard pages and their API modules. Completed task IDs: none. Browser validation pending implementation. No planning blockers. Start FE-01 against BE-02.

### 2026-11-30 03:23 UTC — FE-01 Ralph execution

- Completed tasks: FE-01.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Fixed prompt textarea label associations causing the three reported browser failures. Added exact accessible-name assertions for all six analytical sections and the reflection prompt. Whitespace check passes. Build and browser checks require the runner because local Node is unavailable and Docker access is denied. No progress or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-11-30 03:30 UTC — FE-02 Ralph execution

- Completed tasks: FE-02.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Fixed both test handlers causing the six reported version-request regressions. Existing FE-02 implementation is ready for independent verification. Whitespace check passes; build/browser checks require the runner because Node is unavailable and Docker access is denied. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-11-30 03:34 UTC — FE-03 Ralph execution

- Completed tasks: FE-03.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Implemented Run detail forecast evaluation, saved evidence, and paginated search history with independent retries. Added browser coverage. Whitespace check passes; build and browser verification await the runner because npm is unavailable and Docker access is denied. No protected-file edits or Git-state operations performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-11-30 03:39 UTC — FE-04 Ralph execution

- Completed tasks: FE-04.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Implemented dashboard version filters, shared evaluation metrics, and paired version comparison with reflected-source exclusion. Added browser regression coverage. Whitespace check passes; build and browser verification await the runner because Node is unavailable and Docker access is denied. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-11-30 06:36 UTC — FE-05 Ralph execution

- Completed tasks: FE-05.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Implemented reflection launch/history, idempotent replay, status polling, sample warnings, and evidence retry. Added browser coverage for counts 0/29/30, navigation, stale responses, and failure recovery. Whitespace passes; build/browser checks await runner because Docker access is denied. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-11-30 06:43 UTC — FE-06 Ralph execution

- Completed tasks: FE-06.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Fixed the ambiguous partial-approval test locator and added explicit checks that the unselected confidence proposal remains intact. Whitespace check passes. Build/browser verification requires the runner: Node/npm are unavailable and Docker access is denied. No protected files or Git state changed in this attempt.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
