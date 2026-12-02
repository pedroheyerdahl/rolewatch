# Rolewatch frontend design

Make the job seeker's next decision easy to find and keep the evidence close to
it. See [product context](PRODUCT.md) for the audience and workflow.

## Current screens

| Surface | Pattern |
| --- | --- |
| [Job inbox](web/app/job-workspace.tsx) | Keep the queue and selected job side by side on desktop. On a phone, let people open details and return to the queue. Keep role, company, status, and relevant actions easy to scan. Show the screening reason, source links, and missing evidence in the details. |
| [Search runs](web/app/job-workspace.tsx) | Lead with search status and outcome. Distinguish an empty result from a partial or failed search. Put technical source details behind disclosure. |
| [Settings](web/app/workspace.tsx) | Keep Profile, Search preferences, and Schedule distinct. Make imported or suggested values editable and show when changes are saved. |

## Style defaults

The `:root` block in [`styles.css`](web/app/styles.css) holds the colors, type,
corner radii, and shadows for the current light theme. Read the nearest screen
and its shared styles before adding UI. Reuse the named roles and existing
controls. Keep a screen's layout and spacing with its own rules.

Use neutral surfaces for the workspace and reserve the accent for actions
and selection. Pair status color with a text label. Group information with
alignment, spacing, and dividers. Keep keyboard focus visible and give
icon-only actions an accessible name.

## Review the changed flow

Use Impeccable for substantial visual changes or design reviews. For a redesign,
compare type, density, borders, corner radii, and icons using the same inbox
content. Preview each direction on a predominantly white light canvas and a
predominantly black dark canvas. Give primary and secondary accents consistent
roles across modes. Record the agreed direction here and set its values in CSS.
See the [UI improvement plan](docs/INBOX_REDESIGN.md) for the inbox comparison
and follow-on work.

Review the changed flow at desktop and phone widths with representative fixture
data. Check its primary action and the loading, empty, or error states affected
by the change. Include matched before and after captures and browser check
results when reviewing a material visual change. Start the app as described in the
[development guide](README.md#develop-and-verify), then run from `web/`:

```sh
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test tests/inbox.spec.mjs --grep 'screening verdicts' --trace on
```

The traces show the same example job in the desktop split view and the phone
queue and details. Open a trace with `npx playwright show-trace <path-to-trace.zip>`.

### Debug a browser failure

Playwright writes failure traces to `web/test-results/**/trace.zip`. Open the
failed GitHub Actions run and look under **Summary → Artifacts** for
`playwright-failure-traces`. CI keeps the artifact for seven days.

From `web/`, replace `RUN_ID` with the number at the end of the run URL:

```sh
gh run download RUN_ID --name playwright-failure-traces --dir data/ci-traces/RUN_ID
find data/ci-traces/RUN_ID -name trace.zip
npx playwright show-trace path/to/trace.zip
```

Open the archive for the failing test and inspect the failed action, page
snapshot, console, and network response. If the run has no trace, check the
browser job logs and reproduce the failing test locally with `--trace on`.

### Capture the inbox

Use the same capture command on the baseline and each design preview. It opens
the real app with fictional jobs and saves the desktop inbox, desktop
Applications, phone queue, and phone details under both browser color
preferences. The current light-only app renders its light theme under either
preference.

```sh
cd web
npx playwright install chromium
ROLEWATCH_BROWSER_URL=http://localhost:3039 node tests/capture-inbox.mjs data/inbox-review/baseline
```

Point `ROLEWATCH_BROWSER_URL` at the preview and give it a different output
directory for each comparison. Keep the browser, viewport, and font
environment the same across captures.
