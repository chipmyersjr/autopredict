# Agent instructions

These instructions apply to the entire repository. Read them before planning or implementing work.

## Design authority

- `design/` is the ultimate source of truth for product requirements, scope, architecture, and intended behavior.
- CHIP, the project creator, controls `design/`. Agents may create, edit, rename, or delete design files when CHIP explicitly requests or authorizes those changes while collaborating with them. Agents must not change `design/` on their own initiative. Keep authorized changes within the scope CHIP requested; ordinary implementation work does not authorize design changes.
- Only a subsequent document in `design/` can supersede a requirement in an existing design document. Apply the newer document to the requirements it changes; retain the remaining requirements from the earlier documents.
- Agent plans, implementation choices, code, and progress notes cannot override design requirements.
- Keep design documents only in `design/`. Do not create or retain duplicate design proposals, drafts, snapshots, or outdated versions in `progress/` or elsewhere in the repository. When CHIP authorizes a design update, edit the designated document directly; use version control for history. If design-edit authorization is missing, discuss the proposal in chat rather than saving a parallel design document.
- Read the relevant design documents before planning each epic or implementing its tasks. If document order or conflicting requirements are ambiguous, ask CHIP rather than inventing precedence.
- If requested work conflicts with the design, identify the conflict and ask CHIP to resolve it through a subsequent design document before implementing the conflicting behavior. Continue independent work that remains consistent with the design.

## Operational logging

- Use `backend/app/monitor.py` for operational events and preserve ordinary diagnostic logs. Emit exactly `MONITOR ` at byte zero followed by one UTF-8 JSON object per physical line. Required fields are integer `version: 1`, UTC RFC3339 `timestamp`, `app: "autopredict"`, `level` (DEBUG/INFO/WARN/ERROR; WARNING maps to WARN), `event`, and string `detail`. No other top-level fields except optional `attributes`, no duplicate keys or container/source metadata.
- App/event names must match `^[a-z][a-z0-9]*(_[a-z0-9]+)*$` and fit 64 ASCII bytes. Detail fits 2048 UTF-8 bytes. Attributes have at most 16 unique keys of 1–64 UTF-8 bytes, with only strings up to 512 UTF-8 bytes, finite numbers, or booleans. Omit unavailable values. Entire JSON payload fits 4096 bytes excluding marker/newline. Bound and sanitize before JSON serialization; never truncate encoded JSON.
- Log only safe fixed classifications and identifiers; never credentials, raw prompts, search bodies, or unsanitized exception content. Instrumentation failures must not interrupt work or swallow application exceptions. Prevent duplicate output through propagation.
- `llm_call` counts actual outbound model request attempts, including retries for prediction/reflection, excluding blocked requests. `web_search` counts Brave HTTP dispatch attempts after admission, never reservations or wrappers. Pair `llm_result`/`web_search_result` with the same unique per-attempt `operation_id`, known status, and numeric monotonic `duration_ms`; interrupted attempts may lack outcomes. Search outcomes distinguish successful, empty, and failed. Inspect SDK retries and disclose unobservable attempts without changing retry settings.
- Emit `tool_failure` for each failed tool execution with tool/safe reason, `agent_correction` only for actual corrections with model_turn/safe reason, `prediction_failed` per failed prediction attempt with reason/attempt/next_state, and `prediction_retry` when a retry begins. Include available run_id, game_id, strategy_version, model, workflow, attempt, tool, operation_id within limits. Monitoring is observed-attempt telemetry, never authoritative billing/accounting.
- Preserve business behavior, budgets, durable reservation/dispatch-unknown/terminal semantics, retries, exception handling, and returns. Relevant future changes must extend `backend/tests/test_monitor.py` and boundary tests in `test_agent_services.py`, `test_predictors.py`, `test_reflections.py`, and `test_run_worker.py`, using mocks and final handler output; no paid calls or Monitor dependency.

## Feature observability and Monitor dashboard handoff

- Event and dashboard definitions, including proposed YAML, may live in the governing documents in `design/` and be developed in parallel with the Ralph loop for that design. Keep them aligned with the feature's events as implementation proceeds, subject to the design-edit authorization rules above. Reference those definitions from implementation plans rather than duplicating them in `progress/`; still provide the matching YAML handoff when delivering the feature.
- When a feature needs monitoring, design its events and dashboard together. Identify actual operations, outcomes, failures, and useful numeric measurements. Reuse existing event names and attributes when their meaning matches; emit through the operational logging contract above. Keep names stable, attributes scalar, and measurements numeric with documented units. Define exactly what each event counts: distinguish attempts from outcomes and scheduled work from work that actually begins. Preserve business behavior, avoid duplicate emission, and do not instrument unrelated features without a reason.
- Personal Monitor is intended to render YAML dashboards without application-specific Go or frontend changes. Its planned V1 model uses one YAML file per application with top-level `app: autopredict`, `title`, `icon`, and `panels`. Each panel has a unique `id`, `title`, and `type`: `counter`, `gauge`, `time_series`, `bar`, or `log_table`. Every panel is scoped to the configured app and selected time range. Queries filter events; aggregations calculate values from them. Configuration loads at startup; restart Monitor to reload it.
- Planned query semantics include exact filters on top-level fields and scalar attributes, optional detail substring matching, and AND-combined filters. Planned aggregations include counts, numeric averages, latest numeric values, grouped counts, and fixed time buckets. Missing numeric samples mean unavailable, not zero. Counts cover observed retained events, not authoritative billing or lifetime totals. Average result duration covers only requests with known recorded outcomes.
- Monitor's implemented configuration schema, validator, and passing fixtures take precedence over design examples. Check its current implementation, schema, documentation, and validated examples before claiming compatibility. Do not invent YAML spellings for attribute filters, latest values, dashboard controls, units, or other unspecified options. If this authority is unavailable, label the output **“proposed YAML based on the design; not validated against Monitor.”** Request the current schema only when needed to produce a compatible configuration.

When implementing a feature that needs a dashboard addition:

1. Implement and test the relevant AutoPredict events, including actual emitted output.
2. Explain each event's emission boundary, attributes, types, units, and counting semantics.
3. Include a fenced YAML block in the final response for CHIP to pass to the Monitor repository. Do not write into Monitor from AutoPredict.
4. If an existing AutoPredict dashboard is supplied, preserve unrelated panels and avoid duplicate panel IDs. Identify whether the YAML is a complete replacement or an addition to its `panels` list.
5. Include fictional event examples and identify which events feed each panel.
6. State required Monitor capabilities that are not yet available. Generating YAML does not establish that a dashboard is installed, validated, or working. Validate emitted events in AutoPredict; leave dashboard installation and end-to-end verification to the Monitor workspace.

Illustrative planned YAML only; verify compatibility against Monitor before handoff:

```yaml
app: autopredict
title: AutoPredict
icon: activity
panels:
  - id: llm_calls
    title: LLM request attempts
    type: counter
    query:
      event: llm_call
    aggregation: count

  - id: llm_latency
    title: Average LLM latency (ms)
    type: gauge
    query:
      event: llm_result
    aggregation: avg
    field: attributes.duration_ms
    min: 0
    max: 10000

  - id: llm_activity
    title: LLM attempts over time
    type: time_series
    query:
      event: llm_call
    aggregation: count
    interval: 1m

  - id: errors
    title: Errors by event
    type: bar
    query:
      level: ERROR
    aggregation: count
    group_by: event

  - id: logs
    title: Application logs
    type: log_table
    searchable: true
    columns: [timestamp, level, event, detail]
```

## Local rollout and migrations

- When a change affects the running AutoPredict worker, refresh the local worker before calling the work complete. Use the same Compose project and environment file as the running stack. Changes to bind-mounted Python modules require a worker restart because the worker does not reload them automatically. Rebuild and recreate the worker when its image, dependencies or Compose settings change.
- When a change adds a migration or requires seed data, apply it to the running local AutoPredict stack before reporting the feature complete. Use the existing initialization workflow with the stack's Compose project and runtime environment file. The standard `make build ENV_FILE=<runtime-env-path>` stops the application services before running migrations and seeds, then restarts them after initialization succeeds.
- For a Ralph loop, the agent responsible for delivery owns this rollout after the relevant tasks pass. Use a rollout step that targets the local stack when the runner has access. If Ralph runs in an isolated environment, perform the rollout from the local workspace after the loop finishes. Disposable database checks and completed task commits verify implementation only.
- Confirm the live database is at the expected migration head, the worker is running, and `GET /api/ready` succeeds. For seed-dependent features such as strategy registration, verify the new entry through the live API that serves the UI. Report any rollout or verification blocker explicitly before handing off the feature.

## Change visibility

- Use the dedicated `apply_patch` tool for every manual text-file creation, edit, or deletion so changes appear in the interface's review/diff card. Do not make these edits through shell redirection, Python file writes, or other shell-based replacements. Apply edits directly as patches; do not delete and recreate unchanged files just to generate a review card.
- When a change must be produced by a generator, formatter, dependency manager, or binary-asset tool, explain that exception and report the resulting files for review. If the patch tool is unavailable, tell CHIP before using a fallback editing method.
- After each meaningful batch of file edits, promptly tell CHIP what changed and provide clickable links to the affected files.
- Include a direct diff-review link when the environment provides one. Never invent a diff-checker URL. If no diff link is available, provide the exact `git diff` command for the affected tracked files and identify new files separately so CHIP can review them through their file links.
- Keep change updates concise and send them during the work, not only in the final response.

## Agent planning area

- `progress/` is the agent-maintained area for plans, execution notes, and completion tracking.
- Create, edit, rename, or delete files in `progress/` only during a planning phase explicitly requested or authorized by CHIP. An implementation, fix, tooling, or validation request does not authorize progress edits, and agents must not declare a planning phase on their own to bypass this rule.
- Outside an authorized planning phase, read existing plans as needed and report implementation status, validation evidence, and blockers in chat. Do not update task statuses, completion notes, loop logs, or previous epic folders. Do not create a plan as a prerequisite to carrying out an implementation request.
- During an authorized planning phase, update only the epic folders within the requested scope. Preserve previous epic folders unless CHIP explicitly includes them. These phase and scope restrictions apply to all progress-maintenance instructions below.
- Name epic directories `progress/<design-number>_<part-number>_<descriptive-name>/`. The first number identifies the primary governing design document; the second identifies a stable implementation part within that design. For example, `1_1_mvp_vertical_slice_1` is part 1 of `design/1_mvp.html`, later MVP parts use `1_2_...`, `1_3_...`, and the first ingress part is `3_1_game_info_ingress` under `design/3_game_info_ingress.html`. Start part numbers at 1, reuse existing parts, and do not renumber them when their status changes. Keep the existing `0_init_apps` bootstrap directory as a legacy exception. Plans may reference additional governing design documents.
- Plans and execution notes must reference the governing documents in `design/` rather than copy them. They may record implementation details and validation evidence, but must not serve as alternate product design documents.
- For each epic, maintain both of these plans:
  - `progress/<epic>/backend/plan.md`
  - `progress/<epic>/front_end/plan.md`
- Use the existing `front_end` spelling. Backend and frontend are sibling directories; do not nest one under the other.
- Reuse existing epic directories and plans. Preserve completed work and useful history instead of replacing them on each loop.
- If an epic requires no work in one area, keep its plan and state why that area is not applicable.
- Deliver plans as settled, actionable implementation plans. Resolve scope, behavior, API/data contracts, and implementation choices during planning; do not add tasks such as “finalize contracts,” “consider options,” or “discuss requirements” that defer the planning work to implementation.
- When a decision requires CHIP’s input, initiate that discussion before finishing the plan. Continue independent planning while awaiting the answer, but label affected plans as blocked drafts until the decision is resolved. Do not present unresolved proposals as a final plan or bury the required discussion in a future task.
- Make routine implementation choices within the governing design using agent judgment. Ask CHIP about actual ambiguity, conflicting design requirements, or product decisions that cannot be resolved from existing authority. Record settled decisions in the plans; any required design change still follows the design-authority rules above.

## Planning and execution loop

1. Read the relevant design documents and existing epic plans; inspect the current implementation.
2. During an authorized planning phase, create or update both plans and reference the design documents that authorize the work. Outside that phase, proceed with authorized implementation without editing progress files.
3. Split the epic into small, independently reviewable tasks with stable IDs, a concrete scope, dependencies where needed, acceptance criteria, and appropriate validation.
4. Work through the tasks in dependency order. Report current work and shared API/data contract changes in chat during implementation; update plans only during an authorized planning phase.
5. Validate each task against its acceptance criteria and the governing design. Report results and limitations in chat; record them in progress files only during an authorized planning phase.
6. During an authorized planning phase, mark a task complete only when its implementation and required validation are complete, recording affected files and validation evidence.
7. At the end of each loop, summarize completed work, validation, next steps, and unresolved blockers in chat. Update task statuses and loop logs only during an authorized planning phase. An epic is complete only when all applicable tasks and acceptance criteria are satisfied; recorded statuses may await the next authorized planning update.

## Ralph command handoff

- When setting up or handing off a Ralph loop, include three copy-paste-ready commands in the final response. Label them **Preview**, **Run**, and **Resume** and put each in its own fenced shell block. Use the requested sequence or area configuration consistently and preserve any selected task range and execution options in the corresponding commands. The resume command must include `RALPH_ARGS="--resume"` or add `--resume` to the existing arguments.
- Check that the Codex CLI is available in the terminal where CHIP will run Ralph. If `codex` is absent from that terminal's PATH and a verified executable is available, pass its absolute path with `--codex` in the run and resume commands. A successful preview verifies the task queue and configuration; check the executable separately.
- Use Resume for an interrupted run after inspecting its logs and working tree. Ralph validates the recorded Git HEAD and protected files on resume, so account for any maintenance commit made while a run is paused before handing back the resume command.

## Plan format and progress tracking

Each `plan.md` must include:

- Epic objective and references to governing design documents.
- Area status: `not_started`, `in_progress`, `blocked`, `complete`, or `not_applicable`.
- A task checklist using unchecked boxes for unfinished tasks and checked boxes for completed tasks.
- For each task: stable ID (for example, `BE-01` or `FE-01`), status, scope, dependencies, acceptance criteria, validation, and completion notes.
- A loop log recording the date, completed task IDs, validation results, blockers, and next steps.

Example task:

```markdown
- [ ] BE-01 — Add games endpoint
  - Status: not_started
  - Scope: Describe the bounded change and relevant design requirement.
  - Dependencies: None.
  - Acceptance criteria: Describe observable behavior required for completion.
  - Validation: Specify the relevant checks.
  - Completion notes: Record affected files and actual validation results when done.
```

Task statuses are `not_started`, `in_progress`, `blocked`, and `complete`. Set the checkbox to `[x]` only for `complete`. A blocked task must explain the blocker and what is needed to resolve it. Do not mark incomplete or unvalidated work complete merely because a loop has ended.
