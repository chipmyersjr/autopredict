# Design 14 — XGBoost frontend

Area status: `not_started`

Deliver a locally trained NCAA basketball spread strategy with immutable model versions. Follow [Design 14](../../../design/14_xgboost_strategy.html), the [historical data and Elo foundation](../../../design/13_historical_data_foundation_elo.html) labeled Design 12 in its header, and the [dark UI design](../../../design/10_dark_ui_refresh.html).

## Task checklist

- [ ] FE-01 — Show training and version history
  - Status: not_started
  - Scope: Reuse Strategy Manager’s dark statistical workflow and job status controls. Show cutoff, validation and test MAE and counts, latest and older versions, and actionable untrained or failed status.
  - Dependencies: BE-05.
  - Acceptance criteria: Training and cancel work with existing controls and failed jobs preserve latest. No LLM or tuning controls.
  - Validation: Browser tests for job lifecycle, version publication and responsive history.
  - Completion notes: Pending implementation and validation.

- [ ] FE-02 — Pin XGBoost in the run picker
  - Status: not_started
  - Scope: Use the shared wizard for NCAA basketball, with the latest successful version selected by default. Show untrained guidance and carry the exact pin through Finalize and Run details.
  - Dependencies: FE-01, BE-05.
  - Acceptance criteria: Untrained and unsupported selections are blocked. Earlier model versions remain selectable and recorded. Existing strategies keep their flow.
  - Validation: Controlled picker tests plus real API and worker browser acceptance with a locally trained pinned artifact.
  - Completion notes: Pending implementation and validation.

## Loop log

- 2027-01-01 — Planning complete. Completed task IDs: none. Implementation validation pending. Blockers: none. Next: FE-01 after BE-05.
