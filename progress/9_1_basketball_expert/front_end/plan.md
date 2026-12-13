# BasketballExpert — frontend plan

Area status: `complete`

## Objective and authority

Expose BasketballExpert through existing strategy selection, configuration, history, reflection and Run views while preserving the current layouts. Governing authority: [Design 9](../../../design/9_basketball_expert.html), retaining applicable [agent workflow](../../../design/6_agent_strategy.html), [versioning and evaluation](../../../design/7_evaluation_rag_props_versioning_self_reflection.html), [shared strategies](../../../design/4_shared_strategies.html), and [global league selection](../../../design/8_1_ncaa_basketball_ingress.html) requirements.

## Shared contracts and implementation decisions

- Consume the unchanged strategy endpoints. Extend the agent config type to `{ profile: 'FootballAnalysisExpert' | 'BasketballExpert' }`; preserve the discriminated random/agent union.
- The seeded BasketballExpert identity is `40000000-0000-4000-8000-000000000003`. Production UI uses server-returned IDs, names, descriptions and versions, rather than hardcoding that UUID or injecting a fallback strategy.
- Reuse `DryRunForm`, `StrategiesPage`, version settings/history, reflection components and saved Run details. Current list rendering is already data driven; add rendering changes only where required for correct basketball behavior.
- Strategy availability stays independent of the global league selector. Require explicit strategy/version selection and preserve existing clearing and stale-response protections when league or strategy changes. No dedicated basketball route, category picker or automatic league-to-strategy selection.
- Reuse six analytical prompt fields and existing numeric settings. The backend owns basketball defaults; the browser must not generate replacement V1 content. Existing publication, parent/version IDs, conflict recovery and strategy-scoped reflection contracts remain unchanged.

## Tasks

- [x] FE-01 — Accept basketball identities in the API client
  - Status: complete
  - Scope: Widen `frontend/src/api/strategies.ts` profile union and update controlled strategy fixtures to include both agents and Random Strategy.
  - Dependencies: None; backend contract is settled in the sibling plan.
  - Acceptance criteria: Three strategy records type-check and remain discriminated by strategy type. Existing endpoint paths and response shapes remain unchanged; no casts hide invalid profile config.
  - Validation: Run `npm run build` from `frontend`; extend existing client coverage where needed to exercise the basketball response.
  - Completion notes: Extended the API client profile union and controlled fixtures for BasketballExpert, football, and random strategies; added mocked client coverage. git diff --check passed. Build/browser execution is deferred to the runner because npm is unavailable and Docker access is denied. No protected files or Git state changed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/api/strategies.ts, frontend/tests/agent-clients.spec.ts, progress/9_1_basketball_expert/front_end/plan.md, ralph/basketball-expert-frontend.progress.json. Logs: .git/ralph/8f4a555d89d27036/FE-01-001.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] FE-02 — Verify basketball selection and configuration in existing views
  - Status: complete
  - Scope: Exercise basketball in the guided Run picker and Strategy Manager, making only required integration corrections. Cover initial settings, version history, publishing and reflection review using current components.
  - Dependencies: FE-01; backend BE-02 for real API acceptance.
  - Acceptance criteria: BasketballExpert appears alongside both existing strategies with its server description. Selecting it loads basketball V1 sections and settings; changing strategy clears prior strategy content. Publishing creates a basketball version, preserves V1 and leaves football history unchanged. Unsaved-draft and conflict behavior remain intact. Both agents remain manually selectable under either league.
  - Validation: Extend `strategy-manager.spec.ts`, `version-pinning.spec.ts`, `reflections.spec.ts` and guided-creation coverage at desktop/mobile sizes; verify keyboard selection and readable labels without redesigning the layout.
  - Completion notes: Displayed server strategy descriptions and added controlled basketball coverage for configuration, publication, history isolation, conflicts, reflections, version selection, and desktop/mobile keyboard flows. Whitespace check passed. Build/browser checks await the runner because npm is unavailable and Docker access is denied. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/src/pages/StrategiesPage.tsx, frontend/tests/guided-creation.spec.ts, frontend/tests/reflections.spec.ts, frontend/tests/strategy-manager.spec.ts, frontend/tests/support/basketball.ts, frontend/tests/version-pinning.spec.ts, progress/9_1_basketball_expert/front_end/plan.md, ralph/basketball-expert-frontend.progress.json. Logs: .git/ralph/8f4a555d89d27036/FE-02-002.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] FE-03 — Verify basketball Run execution and saved results
  - Status: complete
  - Scope: Add a controlled basketball Run scenario through the existing progress, details, evaluation and history views, preserving supplied quotes and pinned version identity.
  - Dependencies: FE-02; backend BE-03 and BE-04 for real API acceptance.
  - Acceptance criteria: An NCAA basketball Run submits the explicitly chosen strategy/version and game IDs. Progress survives reopening; terminal details show saved pick, confidence and concise reasoning. Abstentions/skips and evaluation use existing labels and populations. Publishing a later version does not change the saved Run. League switches preserve existing run filtering and clear stale selection/detail state.
  - Validation: Extend existing agent execution, saved reasoning, version pinning and evaluation browser tests with controlled responses; retain football/random regressions and inspect desktop/mobile fit.
  - Completion notes: Added controlled desktop/mobile basketball Run coverage for explicit submission, reopened progress, saved picks/reasoning/quotes, abstention and skip evaluation, version pinning, and league-state clearing. Whitespace checks passed. Build/browser verification awaits the runner: npm is unavailable and Docker access is denied. Protected files and Git state were untouched. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed. Files: frontend/tests/basketball-run.spec.ts, progress/9_1_basketball_expert/front_end/plan.md, ralph/basketball-expert-frontend.progress.json. Logs: .git/ralph/8f4a555d89d27036/FE-03-006.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

- [x] FE-04 — Validate integration with seeded API and worker
  - Status: complete
  - Scope: Extend the disposable real API/worker browser fixture to consume the standard basketball seed and mock local inference/search for a complete basketball scenario.
  - Dependencies: FE-03 and backend BE-05.
  - Acceptance criteria: The seeded identity appears without browser-injected strategy records. A basketball Run completes, reloads saved evidence and pinned settings, and supports existing settlement/evaluation behavior. Strategy Manager history and reflection requests stay scoped to basketball. Existing desktop/mobile league shell and football/random flows continue to pass.
  - Validation: Run `npm run build`, relevant controlled Playwright specs, and `python3 scripts/ralph_browser_check.py --live` from the repository root. Retain existing approved visual baselines and run their checks if shared markup/styles change. Report fixture-backed evidence separately from any optional credentialed Ollama/Brave smoke test.
  - Completion notes: Fixed reflection Run discovery across both leagues while preserving strategy isolation; updated controlled regression coverage. Whitespace and fixture Python syntax checks pass. Build and browser checks await the runner because npm is unavailable and Docker access is denied. No Git operations performed. Independent checks: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed; Frontend build and real API/worker PostgreSQL browser acceptance passed. Files: frontend/src/components/Reflections.tsx, frontend/tests/evaluation-flow-live.spec.ts, frontend/tests/reflections.spec.ts, frontend/tests/strategies-live.spec.ts, frontend/tests/support/live_backend.py, progress/9_1_basketball_expert/front_end/plan.md, ralph/basketball-expert-frontend.progress.json. Logs: .git/ralph/8f4a555d89d27036/FE-04-008.*. Controlled-provider automated acceptance only; live Ollama/Brave compatibility and prediction quality are not established.

## Loop log

- 2026-12-12 — Planning only. Completed task IDs: none. Inspected Design 9 and supporting designs, current strategy client, data-driven Strategy Manager, guided Run integration and existing browser fixtures/specs. Checked dependencies against the sibling backend plan. No build or browser tests run for this documentation-only change. Blockers: none identified. Next: FE-01, then FE-02; real API acceptance follows backend delivery.

### 2026-12-13 00:28 UTC — FE-01 Ralph execution

- Completed tasks: FE-01.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Extended the API client profile union and controlled fixtures for BasketballExpert, football, and random strategies; added mocked client coverage. git diff --check passed. Build/browser execution is deferred to the runner because npm is unavailable and Docker access is denied. No protected files or Git state changed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 00:33 UTC — FE-02 Ralph execution

- Completed tasks: FE-02.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Displayed server strategy descriptions and added controlled basketball coverage for configuration, publication, history isolation, conflicts, reflections, version selection, and desktop/mobile keyboard flows. Whitespace check passed. Build/browser checks await the runner because npm is unavailable and Docker access is denied.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 05:28 UTC — FE-03 Ralph execution

- Completed tasks: FE-03.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed.
- Completion notes: Added controlled desktop/mobile basketball Run coverage for explicit submission, reopened progress, saved picks/reasoning/quotes, abstention and skip evaluation, version pinning, and league-state clearing. Whitespace checks passed. Build/browser verification awaits the runner: npm is unavailable and Docker access is denied. Protected files and Git state were untouched.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.

### 2026-12-13 05:46 UTC — FE-04 Ralph execution

- Completed tasks: FE-04.
- Validation: Whitespace passed; Start sandbox database passed; Build current backend and fixture dependencies passed; Build shared isolated browser image passed; Frontend build and controlled browser regressions passed; Frontend build and real API/worker PostgreSQL browser acceptance passed.
- Completion notes: Fixed reflection Run discovery across both leagues while preserving strategy isolation; updated controlled regression coverage. Whitespace and fixture Python syntax checks pass. Build and browser checks await the runner because npm is unavailable and Docker access is denied. No Git operations performed.
- Next: Continue the configured task sequence; live-provider verification remains separately reported.
