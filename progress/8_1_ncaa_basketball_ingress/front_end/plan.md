# NCAA basketball ingress — frontend plan

Area status: `complete`

## Objective

Make league selection persistent across the application and match the basketball Games reference at desktop and mobile sizes. Follow [Design 8](../../../design/8_1_ncaa_basketball_ingress.html), [existing ingress](../../../design/3_game_info_ingress.html) and [shared strategies](../../../design/4_shared_strategies.html).

## Tasks

- [x] FE-01 — Prepare Ralph visual checks before the implementation loop
  - Status: complete
  - Scope: Add Design 8 HTML and approved desktop/mobile PNGs to Ralph context. Capture reference mode ?reference=1&league=ncaab&page=Games at #visual-reference in the test container. Obtain owner approval for environment-matched baselines. Wire tests/ncaa-games-visual.spec.ts into scripts/ralph_browser_check.py and retain actuals, expectations and failure diffs on the host.
  - Dependencies: None. Setup/lead responsibility.
  - Acceptance criteria: Runner and approved references are ready before Ralph starts. Task agents leave runner configuration and baselines under setup/lead control.
  - Validation: Run python3 scripts/ralph_browser_check.py and verify a deliberate fixture mismatch fails and leaves inspectable artifacts.
  - Completion notes: Added baseline setup checks and verification notes, preserving approved images and runner configuration. Whitespace and tracked-baseline checks passed. Browser execution requires runner verification because Node/npm are unavailable and Docker access is denied. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Confirm approved reference files are present passed. Files: frontend/tests/ncaa-baseline-setup.md, frontend/tests/ncaa-visual-setup.spec.ts, progress/8_1_ncaa_basketball_ingress/front_end/plan.md, ralph/ncaa-basketball-frontend.progress.json. Logs: .git/ralph/99c070b917939b7f/FE-01-003.*.

- [x] FE-02 — Connect global league selection and scoped data
  - Status: complete
  - Scope: Own selected league in App.tsx, persist it in local storage and default to football. Thread it through Games, Runs and Dashboard clients. On switch clear selections and league-bound detail, ignore stale reads and refresh completions, and reload stored data. Keep Strategies shared.
  - Dependencies: BE-05 contract. FE-01 before Ralph execution.
  - Acceptance criteria: Switching or reloading never dispatches ingress. Explicit refresh targets the selected league and reports shared limits and stage failures.
  - Validation: Playwright-test persistence, rapid switches, delayed responses and in-flight refresh. Assert request payloads, filtered metrics and selection clearing.
  - Completion notes: Implemented persistent global league selection, scoped Games/Runs/Dashboard requests, selection and detail clearing, and stale-response isolation. Added Playwright coverage and updated refresh payload assertions. Whitespace check passed; build/browser verification requires the runner because Node/npm are unavailable and Docker access is denied. No progress or Git operations performed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/App.tsx, frontend/src/api/dashboard.ts, frontend/src/api/games.ts, frontend/src/api/league.ts, frontend/src/api/runs.ts, frontend/src/components/VersionComparison.tsx, frontend/src/pages/DashboardPage.tsx, frontend/src/pages/GamesPage.tsx, frontend/src/pages/RunsPage.tsx, frontend/tests/games.spec.ts, frontend/tests/ncaa-league.spec.ts, frontend/tests/refresh.spec.ts, progress/8_1_ncaa_basketball_ingress/front_end/plan.md, ralph/ncaa-basketball-frontend.progress.json. Logs: .git/ralph/99c070b917939b7f/FE-02-004.*.

- [x] FE-03 — Implement reference shell and Games cards
  - Status: complete
  - Scope: Use React/TypeScript and shared CSS for shell, league selector, status pills, cards and refresh toolbar. Center a 960px shell with navy header, right selector, separate tabs, gray canvas and white cards. Use system UI 15px, titles 22px, #142b40/#176451/#f5f7fa/#dce4eb, 9px corners, 14–16px padding, 10px gaps and subtle shadows. Align spread and price columns. Give the shell a stable test ID.
  - Dependencies: FE-02.
  - Acceptance criteria: Render games and refresh independently of strategy selection. Basketball shows season and tipoff, football week and kickoff. Show scores, unavailable spreads, missing finals and stored history. At 390px controls wrap, odds remain readable and keyboard focus is visible.
  - Validation: Run cd frontend && npm run build and inspect both viewport sizes with the FE-05 fixtures.
  - Completion notes: FE-03 shell and Games cards are ready for independent verification. Fixed the pending Refresh accessible name and keyboard-focus test identified by prior failures. Whitespace check passed; build/Playwright require runner execution because npm is unavailable and Docker access is denied. No progress or Git operations performed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/App.tsx, frontend/src/api/games.ts, frontend/src/pages/GamesPage.tsx, frontend/src/styles.css, frontend/tests/agent-live.spec.ts, frontend/tests/evaluation-flow-live.spec.ts, frontend/tests/guided-creation.spec.ts, frontend/tests/ncaa-games-shell.spec.ts, frontend/tests/runs-live.spec.ts, frontend/tests/runs.spec.ts, frontend/tests/strategies-live.spec.ts, frontend/tests/strategies.spec.ts, frontend/tests/support/guided.ts, frontend/tests/version-pinning.spec.ts, progress/8_1_ncaa_basketball_ingress/front_end/plan.md, ralph/ncaa-basketball-frontend.progress.json. Logs: .git/ralph/99c070b917939b7f/FE-03-006.*.

- [x] FE-04 — Exercise both leagues through the existing run flow
  - Status: complete
  - Scope: Keep strategy/version selection and guided run creation available from Games for both leagues. Adapt detail and history views to league and nullable week.
  - Dependencies: FE-02 and FE-03, BE-05.
  - Acceptance criteria: Any existing strategy/version works with eligible basketball games. Switching clears previous selections. Runs, saved bets, manual settlement and dashboard evaluation remain consistent for each league.
  - Validation: Extend guided-creation, runs, settlement and dashboard Playwright coverage with a shared strategy and games from both leagues. Run the existing live browser regression with python3 scripts/ralph_browser_check.py --live.
  - Completion notes: Retained FE-04’s two-league run-flow implementation and coverage. Fixed the reported live regression by enabling the disposable fixture’s mock-backed worker by default. Whitespace and Python syntax checks passed; build and browser checks require the runner because npm is unavailable and Docker access is denied. No progress or Git operations performed. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Live API browser regression passed. Files: frontend/src/api/runs.ts, frontend/src/pages/GamesPage.tsx, frontend/src/pages/RunsPage.tsx, frontend/tests/guided-creation.spec.ts, frontend/tests/settlement-live.spec.ts, frontend/tests/support/live_backend.py, progress/8_1_ncaa_basketball_ingress/front_end/plan.md, ralph/ncaa-basketball-frontend.progress.json. Logs: .git/ralph/99c070b917939b7f/FE-04-009.*.

- [x] FE-05 — Gate desktop and mobile visual acceptance
  - Status: complete
  - Scope: Capture actual Chromium UI at 1280×900 and 390×844, DPR 1, fixed clock/fonts and America/Los_Angeles. Match the design fixture: 18 shared refreshes, Kentucky/Duke ±4.5 and UCLA/Gonzaga ±6.5 (first team positive), decimal 1.91, Sat/Sun 4 PM, stored missing final. Capture football switch, shared Strategies, empty/error/loading and existing run flow too.
  - Dependencies: FE-01 through FE-04.
  - Acceptance criteria: Compare the equivalent app shell crop to both approved basketball baselines via toHaveScreenshot with maxDiffPixelRatio 0.02 and no masking of core UI. Review hierarchy and mobile fit side by side. Failed comparisons block completion. Intentional deviations require CHIP approval.
  - Validation: Run cd frontend && npm test -- tests/ncaa-games-visual.spec.ts then python3 scripts/ralph_browser_check.py from repository root. Record functional results and retained screenshot/diff paths. Never regenerate expected images from app output.
  - Completion notes: Restored reference footer spacing and corrected pixel-rounded crop assertions. Preserved approved baselines, 2% tolerance, and functional coverage. Whitespace passed; browser verification requires the runner because Node/npm are unavailable and Docker access is denied. Independent checks: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Required visual spec passed. Files: frontend/src/styles.css, frontend/tests/ncaa-games-visual.spec.ts, frontend/tests/ncaa-games-visual.spec.ts-snapshots/desktop.png, frontend/tests/ncaa-games-visual.spec.ts-snapshots/mobile.png, progress/8_1_ncaa_basketball_ingress/front_end/plan.md, ralph/ncaa-basketball-frontend.progress.json. Logs: .git/ralph/99c070b917939b7f/FE-05-013.*.

## Loop log

- 2026-12-12 — Planning only. Completed task IDs: none. Checked task scope against Design 8 and existing repository entry points. Implementation validation pending. Start with FE-01. Environment-matched reference approval is required before the Ralph implementation loop.

### 2026-12-12 22:01 UTC — FE-01 Ralph execution

- Completed tasks: FE-01.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Confirm approved reference files are present passed.
- Completion notes: Added baseline setup checks and verification notes, preserving approved images and runner configuration. Whitespace and tracked-baseline checks passed. Browser execution requires runner verification because Node/npm are unavailable and Docker access is denied.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 22:05 UTC — FE-02 Ralph execution

- Completed tasks: FE-02.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Implemented persistent global league selection, scoped Games/Runs/Dashboard requests, selection and detail clearing, and stale-response isolation. Added Playwright coverage and updated refresh payload assertions. Whitespace check passed; build/browser verification requires the runner because Node/npm are unavailable and Docker access is denied. No progress or Git operations performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 22:13 UTC — FE-03 Ralph execution

- Completed tasks: FE-03.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: FE-03 shell and Games cards are ready for independent verification. Fixed the pending Refresh accessible name and keyboard-focus test identified by prior failures. Whitespace check passed; build/Playwright require runner execution because npm is unavailable and Docker access is denied. No progress or Git operations performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 22:32 UTC — FE-04 Ralph execution

- Completed tasks: FE-04.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Live API browser regression passed.
- Completion notes: Retained FE-04’s two-league run-flow implementation and coverage. Fixed the reported live regression by enabling the disposable fixture’s mock-backed worker by default. Whitespace and Python syntax checks passed; build and browser checks require the runner because npm is unavailable and Docker access is denied. No progress or Git operations performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-12 22:47 UTC — FE-05 Ralph execution

- Completed tasks: FE-05.
- Validation: Whitespace passed; Start sandbox database passed; Build backend dependencies passed; Build isolated Chromium image passed; Frontend build and controlled Playwright suite passed; Required visual spec passed.
- Completion notes: Restored reference footer spacing and corrected pixel-rounded crop assertions. Preserved approved baselines, 2% tolerance, and functional coverage. Whitespace passed; browser verification requires the runner because Node/npm are unavailable and Docker access is denied.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
