# Design 14 — XGBoost frontend

Area status: `complete`

Deliver a locally trained NCAA basketball spread strategy with immutable model versions. Follow [Design 14](../../../design/14_xgboost_strategy.html), the [historical data and Elo foundation](../../../design/13_historical_data_foundation_elo.html) labeled Design 12 in its header, and the [dark UI design](../../../design/10_dark_ui_refresh.html).

## Task checklist

- [x] FE-01 — Show training and version history
  - Status: complete
  - Scope: Reuse Strategy Manager’s dark statistical workflow and job status controls. Show cutoff, validation and test MAE and counts, latest and older versions, and actionable untrained or failed status.
  - Dependencies: BE-05.
  - Acceptance criteria: Training and cancel work with existing controls and failed jobs preserve latest. No LLM or tuning controls.
  - Validation: Browser tests for job lifecycle, version publication and responsive history.
  - Completion notes: Strategy Manager now supports XGBoost training and cancellation, preserves the latest published version after failure, and shows cutoff, MAE, and game counts for current and older versions. Added browser coverage for the job lifecycle and mobile history. TypeScript, production build, and whitespace checks passed. The sandbox blocked the local Playwright server, so browser verification remains with the runner. Run-picker support remains scoped to FE-02. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed. Files: frontend/src/api/strategies.ts, frontend/src/components/EloManager.tsx, frontend/src/components/XGBoostManager.tsx, frontend/src/pages/GamesPage.tsx, frontend/src/pages/StrategiesPage.tsx, frontend/tests/xgboost-manager.spec.ts, progress/14_1_xgboost_strategy/front_end/plan.md, ralph/xgboost-frontend.progress.json. Logs: .git/ralph/4d0c658ad7f26030/FE-01-001.*.

- [x] FE-02 — Pin XGBoost in the run picker
  - Status: complete
  - Scope: Use the shared wizard for NCAA basketball, with the latest successful version selected by default. Show untrained guidance and carry the exact pin through Finalize and Run details.
  - Dependencies: FE-01, BE-05.
  - Acceptance criteria: Untrained and unsupported selections are blocked. Earlier model versions remain selectable and recorded. Existing strategies keep their flow.
  - Validation: Controlled picker tests plus real API and worker browser acceptance with a locally trained pinned artifact.
  - Completion notes: The NCAA basketball picker defaults to the newest compatible XGBoost version, blocks untrained and unsupported selections, and preserves the exact pin through Finalize and saved Run details. The prior run passed all XGBoost checks. I updated the Elo regression test to select eligible games explicitly before clearing the selection, addressing a possible cause of its timeout. The production build and whitespace checks passed. The sandbox denied Docker access and local browser port binding, so the runner must verify the Elo retry and full browser suite independently. Independent checks: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed; Browser acceptance with real API and worker passed. Files: frontend/src/api/strategies.ts, frontend/src/components/VersionSettings.tsx, frontend/src/pages/GamesPage.tsx, frontend/src/pages/RunsPage.tsx, frontend/src/styles.css, frontend/tests/elo-run-live.spec.ts, frontend/tests/xgboost-run-live.spec.ts, frontend/tests/xgboost-run.spec.ts, progress/14_1_xgboost_strategy/front_end/plan.md, ralph/xgboost-frontend.progress.json. Logs: .git/ralph/4d0c658ad7f26030/FE-02-003.*.

## Loop log

- 2027-01-01 — Planning complete. Completed task IDs: none. Implementation validation pending. Blockers: none. Next: FE-01 after BE-05.

### 2027-01-01 23:50 PST — FE-01 Ralph execution

- Completed tasks: FE-01.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed.
- Completion notes: Strategy Manager now supports XGBoost training and cancellation, preserves the latest published version after failure, and shows cutoff, MAE, and game counts for current and older versions. Added browser coverage for the job lifecycle and mobile history. TypeScript, production build, and whitespace checks passed. The sandbox blocked the local Playwright server, so browser verification remains with the runner. Run-picker support remains scoped to FE-02.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2027-01-02 00:11 PST — FE-02 Ralph execution

- Completed tasks: FE-02.
- Validation: Whitespace passed; Prepare sandbox database passed; Build backend dependencies passed; Build browser image passed; Frontend build and controlled Playwright suite passed; Browser acceptance with real API and worker passed.
- Completion notes: The NCAA basketball picker defaults to the newest compatible XGBoost version, blocks untrained and unsupported selections, and preserves the exact pin through Finalize and saved Run details. The prior run passed all XGBoost checks. I updated the Elo regression test to select eligible games explicitly before clearing the selection, addressing a possible cause of its timeout. The production build and whitespace checks passed. The sandbox denied Docker access and local browser port binding, so the runner must verify the Elo retry and full browser suite independently.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
