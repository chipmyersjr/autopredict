# Dark UI refresh

Area status: `not_started`

Refresh the existing React workspace in two phases. Use the [Design 10 interactive reference, implementation requirements and UI-01 through UI-06](../../../design/10_dark_ui_refresh.html) as the visual contract. Keep the existing routes, dependencies and API clients.

## Tasks

- [ ] FE-01 — Dark theme and responsive navigation
  - Status: `not_started`
  - Scope: Define the design tokens and shared surface, typography, numeric, control, dialog, focus and status styles in `frontend/src/styles.css`. Replace the horizontal navigation in `App.tsx` with the 224px desktop sidebar and, at 768px and below, a labeled menu and visible league selector. Bind both layouts to the existing league state and hash links.
  - Dependencies: None.
  - Acceptance criteria: The active destination is announced. The drawer supports touch and keyboard, closes on navigation, Escape and backdrop click, and restores focus. League selection persists across reloads, switching leagues from run detail returns to Runs, Strategy Manager remains league-independent, and browser Back/Forward works. Shared styles meet the design's contrast and reduced-motion requirements.
  - Validation: Compare the reference and running app side by side on desktop and mobile. Exercise both leagues, keyboard focus, drawer dismissal and history navigation, including the 768px breakpoint. Check representative normal, disabled, error and dialog states before starting FE-02. Run the shell and league Playwright specs.
  - Completion notes: Pending implementation.

- [ ] FE-02 — Restyle all views and verify visual and functional coverage
  - Status: `not_started`
  - Dependencies: FE-01.
  - Scope: Apply the shared styles to Games cards, current/history controls, refresh dialogs and the three-step run wizard. Cover Runs and detail, including execution progress, retry, settlement, evaluation, saved reasoning and provenance. Style Dashboard metrics, filters, chart and recent results using existing calculations. Cover Strategy Manager configuration, version history and comparison, publishing, conflicts, dirty drafts and reflection review.
  - Acceptance criteria: Existing controls, data, unavailable reasons and recovery paths remain accessible. Numeric columns align, charts and status labels are legible, and wide tables scroll locally without page overflow at 390px. All routes and nested views satisfy UI-01 through UI-06.
  - Validation: Compare actual renders to the HTML preview before updating Playwright screenshot coverage. At 1440×900 and 390×844 cover Games for both leagues, wizard, Runs, run detail, Dashboard and Strategies. Include representative loading, empty, error and dialog states. Review screenshot diffs before accepting baselines. Preserve accessible names, test IDs and behavioral assertions. Run `npm run build` and `npm test` from `frontend/` in the normal test environment.
  - Completion notes: Pending implementation and visual review.

## Loop log

- 2026-12-29 — Planning complete. Checked scope and validation against Design 10, the current app shell and existing Playwright suites. Completed task IDs: none. Blockers: none. Next: FE-01.
