# Historical data foundation and score-aware Elo — frontend

Area status: `in_progress`

Expose full-week basketball schedules, historical sync coverage and manual Elo training through the existing dark shell and simulated-run wizard.

Governing scope and acceptance: [historical data foundation and Elo, §§1–9](../../../design/13_historical_data_foundation_elo.html). Apply the existing [basketball ingress](../../../design/8_1_ncaa_basketball_ingress.html), [shared strategy catalog](../../../design/4_shared_strategies.html), [versioning and evaluation](../../../design/7_evaluation_rag_props_versioning_self_reflection.html) and [dark UI](../../../design/10_dark_ui_refresh.html) conventions. Cross-area dependencies refer to the [backend plan](../backend/plan.md).

## Task checklist

- [x] FE-01 — Full-week Games list and run game selection
  - Status: complete
  - Scope (phase 2): Extend api/games.ts and GamesPage.tsx with This week (current) and Next 7 days (next_7_days). Use the same league/window query in Games and wizard step 2. Render provider date precision and authoritative quote eligibility.
  - Dependencies: BE-04.
  - Acceptance criteria: Every returned day appears. TBD tips are labeled. Games without a valid spread show “No spread available” and cannot enter Finalize. Revalidate selected games on range, league or refresh changes.
  - Validation: Playwright fixtures cover days 1–7, a Pacific week boundary, canceled/TBD games, lost eligibility and rapid league/window switching.
  - Completion notes: Games and the run picker share This week and Next 7 days ranges. They show Pacific dates, label TBD tips, and prevent games without an eligible spread from reaching Finalize. Selections revalidate after range, league, or refresh changes. Updated the reported browser regressions to check the current Runs table and saved details. The frontend build and whitespace check passed, and Playwright discovered 214 tests. Local browser execution was blocked by sandbox restrictions on localhost and Docker, so independent verification is pending. Free-provider coverage and deployment remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/api/games.ts, frontend/src/pages/GamesPage.tsx, frontend/src/styles.css, frontend/tests/basketball-run.spec.ts, frontend/tests/games.spec.ts, frontend/tests/ncaa-games-shell.spec.ts, frontend/tests/ncaa-games-visual.spec.ts, frontend/tests/runs.spec.ts, frontend/tests/saved-reasoning.spec.ts, frontend/tests/settlement.spec.ts, frontend/tests/strategies.spec.ts, frontend/tests/version-pinning.spec.ts, frontend/tests/weekly-games.spec.ts, progress/13_1_historical_data_foundation_elo/front_end/plan.md, ralph/historical-elo-frontend.progress.json. Logs: .git/ralph/31f5068326fb76a4/FE-01-002.*.

- [x] FE-02 — Independent refresh feedback
  - Status: complete
  - Scope (phase 2): Read schedule_results and odds from stage_outcomes on the existing Refresh action. Display provider messages, exact required_env and remediation. Reload saved games when data_changed is true, including partial outcomes.
  - Dependencies: BE-04.
  - Acceptance criteria: Users can distinguish updated schedules from missing prices, rejected keys, quota pauses and outages. Saved games remain readable after a failed stage.
  - Validation: Mock both successful, either failing, both missing, empty schedules and restored credentials in refresh.spec.ts. Verify the visible provider states and the rows after reload.
  - Completion notes: Refresh now shows separate schedule and spread outcomes with provider messages, exact environment variable names, and remediation. Saved games reload whenever data_changed is true, including after partial success. Six controlled browser scenarios cover success, rejected or missing credentials, outage, quota pause, empty results, and retry after credentials are restored. The frontend build and whitespace check passed, and Playwright discovered 220 tests. The sandbox blocked the local browser server, so execution is pending independent verification. Free-provider coverage and deployment remain unverified. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/api/games.ts, frontend/src/pages/GamesPage.tsx, frontend/tests/refresh.spec.ts, progress/13_1_historical_data_foundation_elo/front_end/plan.md, ralph/historical-elo-frontend.progress.json. Logs: .git/ralph/31f5068326fb76a4/FE-02-003.*.

- [x] FE-03 — Historical coverage and manual sync
  - Status: complete
  - Scope (phase 3): Add Data Management to App.tsx with the shared league selector and Design 10 shell. Use §5 endpoints for coverage, start, progress, errors and cancel. Recover active/latest job ID from coverage on navigation or reload and stop polling at terminal status or league change.
  - Dependencies: BE-05.
  - Acceptance criteria: One Sync Historical Data action becomes disabled Syncing… while active. Show progress, counts, seasons, line coverage, quota, last success and a details drawer with source, slice, checkpoint, gaps, errors and cancel. Distinguish unknown denominators, empty, bulk-only, partial, paused, failed, canceled and unsupported league views.
  - Validation: Browser-test start, duplicate click, reload, cancel, resume and unsupported leagues. Check key remediation, paged errors, keyboard access, stacked mobile metrics and horizontal table scrolling.
  - Completion notes: Fixed the duplicate first-page request in the historical sync details drawer. The error list now fetches only while the drawer is open and retains its page for the selected job. The Playwright assertion still requires the exact offset sequence [0, 50, 0]. Frontend build and whitespace checks passed. The sandbox blocked Playwright’s localhost server, so browser execution remains pending independent verification. Free-provider and deployment checks remain outstanding. Review tracked changes with `git diff -- frontend/src/App.tsx frontend/src/styles.css`. New files are [historical.ts](/Users/chipnyers/Desktop/apps/autopredict/frontend/src/api/historical.ts), [DataManagementPage.tsx](/Users/chipnyers/Desktop/apps/autopredict/frontend/src/pages/DataManagementPage.tsx), and [historical-data.spec.ts](/Users/chipnyers/Desktop/apps/autopredict/frontend/tests/historical-data.spec.ts). Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/App.tsx, frontend/src/api/historical.ts, frontend/src/pages/DataManagementPage.tsx, frontend/src/styles.css, frontend/tests/historical-data.spec.ts, progress/13_1_historical_data_foundation_elo/front_end/plan.md, ralph/historical-elo-frontend.progress.json. Logs: .git/ralph/31f5068326fb76a4/FE-03-006.*.

- [x] FE-04 — Elo training and version history in Strategy Manager
  - Status: complete
  - Scope (phase 4): Extend api/strategies.ts and StrategiesPage.tsx with an explicit elo type. Render training start season, K, home advantage and carry. Start and poll the training job, reattach on reload and refresh versions after publication. Render cutoff, staleness, coverage, test metrics and version history from the selected artifact.
  - Dependencies: BE-07.
  - Acceptance criteria: The untrained card is visible. Insufficient data has actionable feedback. Failed retraining retains the previous model. Unsupported leagues explain compatibility. Empty and unavailable metrics remain distinguishable from zero.
  - Validation: Browser-test untrained, running, failed, stale and newly trained states, selecting an old version, unsupported leagues and existing Random/Agent manager views.
  - Completion notes: Implemented Elo training and immutable version history in Strategy Manager. Training reconnects after reload, failed retraining preserves the previous model, and successful publication refreshes the version list. Reports show the selected artifact’s cutoff, staleness, coverage, and test metrics. The training start season defaults to 2014 and is editable. Frontend build and whitespace checks passed. Playwright discovered 228 tests, including three new Elo scenarios. The sandbox blocked the local Playwright server, so browser execution awaits independent verification. Free-provider and deployment checks remain outstanding. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/App.tsx, frontend/src/api/strategies.ts, frontend/src/components/EloManager.tsx, frontend/src/pages/StrategiesPage.tsx, frontend/src/styles.css, frontend/tests/elo-manager.spec.ts, progress/13_1_historical_data_foundation_elo/front_end/plan.md, ralph/historical-elo-frontend.progress.json. Logs: .git/ralph/31f5068326fb76a4/FE-04-007.*.

- [ ] FE-05 — Pinned Elo in both wizard entry points and saved Run details
  - Status: not_started
  - Scope (phase 4): Extend GamesPage.tsx, VersionSettings.tsx and the saved run view. Use the shared strategy catalog, filter Elo versions by trained basketball compatibility, default to the latest and preserve an explicit older selection through Games and Finalize. Submit strategy_id and strategy_version_id via the existing run API.
  - Dependencies: FE-01, FE-04, BE-08.
  - Acceptance criteria: Games → Create simulated run and Runs → New simulated run show Elo alongside existing strategies. Untrained or unsupported choices explain why Continue is disabled. The summary displays the selected version, cutoff, MOV, K, home advantage and carry. Saved Run details show the same version.
  - Validation: Build the frontend and run Playwright strategy, version-pinning and guided-run regressions for Random and both Agents. Train locally, select a compatible artifact, execute a real local simulation and inspect the saved run. Capture desktop/mobile picker and selected-version summary screenshots and compare with §7 and Design 10.
  - Completion notes: Pending implementation and validation.

## Loop log

- 2026-12-30 — Planning only. Completed task IDs: none. Checked design coverage, existing entry points and cross-area dependencies. Implementation validation is pending. Planning blockers: none. Next: FE-01 once the BE-04 fixtures are available.

### 2026-12-31 16:12 PST — FE-01 Ralph execution

- Completed tasks: FE-01.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Games and the run picker share This week and Next 7 days ranges. They show Pacific dates, label TBD tips, and prevent games without an eligible spread from reaching Finalize. Selections revalidate after range, league, or refresh changes. Updated the reported browser regressions to check the current Runs table and saved details. The frontend build and whitespace check passed, and Playwright discovered 214 tests. Local browser execution was blocked by sandbox restrictions on localhost and Docker, so independent verification is pending. Free-provider coverage and deployment remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 16:15 PST — FE-02 Ralph execution

- Completed tasks: FE-02.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Refresh now shows separate schedule and spread outcomes with provider messages, exact environment variable names, and remediation. Saved games reload whenever data_changed is true, including after partial success. Six controlled browser scenarios cover success, rejected or missing credentials, outage, quota pause, empty results, and retry after credentials are restored. The frontend build and whitespace check passed, and Playwright discovered 220 tests. The sandbox blocked the local browser server, so execution is pending independent verification. Free-provider coverage and deployment remain unverified.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 16:25 PST — FE-03 Ralph execution

- Completed tasks: FE-03.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Fixed the duplicate first-page request in the historical sync details drawer. The error list now fetches only while the drawer is open and retains its page for the selected job. The Playwright assertion still requires the exact offset sequence [0, 50, 0]. Frontend build and whitespace checks passed. The sandbox blocked Playwright’s localhost server, so browser execution remains pending independent verification. Free-provider and deployment checks remain outstanding. Review tracked changes with `git diff -- frontend/src/App.tsx frontend/src/styles.css`. New files are [historical.ts](/Users/chipnyers/Desktop/apps/autopredict/frontend/src/api/historical.ts), [DataManagementPage.tsx](/Users/chipnyers/Desktop/apps/autopredict/frontend/src/pages/DataManagementPage.tsx), and [historical-data.spec.ts](/Users/chipnyers/Desktop/apps/autopredict/frontend/tests/historical-data.spec.ts).
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-31 16:31 PST — FE-04 Ralph execution

- Completed tasks: FE-04.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Implemented Elo training and immutable version history in Strategy Manager. Training reconnects after reload, failed retraining preserves the previous model, and successful publication refreshes the version list. Reports show the selected artifact’s cutoff, staleness, coverage, and test metrics. The training start season defaults to 2014 and is editable. Frontend build and whitespace checks passed. Playwright discovered 228 tests, including three new Elo scenarios. The sandbox blocked the local Playwright server, so browser execution awaits independent verification. Free-provider and deployment checks remain outstanding.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
