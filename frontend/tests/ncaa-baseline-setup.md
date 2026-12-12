NCAA visual setup (FE-01)
========================

The owner-approved expectations are `ncaa-baselines/desktop.png` and
`ncaa-baselines/mobile.png`. Task agents must not regenerate them. Their shell
crops are 912×667 and 366×682, from 1280×900 and 390×844 viewports respectively.
Design 8 reference mode uses `?reference=1&league=ncaab&page=Games` and crops
`#visual-reference`; the actual app must use an equivalent shell crop.

The existing controlled browser command discovers `ncaa-visual-setup.spec.ts`
with the rest of the functional suite. This setup check decodes both committed
PNGs in Chromium and retains expected, actual and deliberate mismatch images
under Playwright's `test-results` output directory. The runner mounts that
directory at `frontend/test-results/ncaa` on the host.

FE-05 must add `ncaa-games-visual.spec.ts`; the existing browser wrapper's
`--visual` option explicitly selects it and retains output in
`test-results/visual-gate`. Use `toHaveScreenshot`, the supplied expectations,
`maxDiffPixelRatio: 0.02`, DPR 1, fixed clock/fonts, Chromium and
America/Los_Angeles. Preserve the existing functional tests. This setup check
does not substitute for that application comparison.

Before accepting FE-05, deliberately change one fixture team or spread in a
temporary test run, verify the visual command exits unsuccessfully and inspect
its expected, actual and diff artifacts. Restore that fixture change using a
patch. Do not update expectations to accept the mismatch.
