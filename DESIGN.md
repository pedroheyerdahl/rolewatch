# Rolewatch frontend design

Make the job seeker's next decision easy to find and keep the evidence close to
it. See [product context](PRODUCT.md) for the audience and workflow.

## Current screens

| Surface | Pattern |
| --- | --- |
| [Public entry](web/app/(public)/page.tsx) | The landing page at `/` introduces AI search and matching. Silent walkthroughs show first search setup, application tracking, and Stats & Trends. A diagram explains adaptive search. The sign-in action opens the workspace at `/inbox`. Keep invitation and sign-in errors with the Google sign-in action. |
| [Job inbox](web/components/job-workspace.tsx) | Keep the queue and selected job side by side on desktop. On a phone, let people open details and return to the queue. Keep role, company, status, and relevant actions easy to scan. Show the screening reason, source links, and missing evidence in the details. |
| [Search runs](web/components/search-runs.tsx) | Show queued, collecting, screening, and paused runs under Active, followed by finished runs under Recent runs. Use compact rows with a state icon, neutral status label, run type, and time. Show provider billing issues in the row summary. Active rows start open so controls are visible. Expanded rows show screening outcomes, collection steps, and source issues grouped by category. |
| [First search](web/components/first-search.tsx) | Show one setup action at a time and keep progress in view. Reuse résumé import and manual profile entry. Ask for target work and residence in guided Search preferences. Let users set pay preferences there if they want. Show progress in the inbox and let users retry an incomplete search. |
| [Settings](web/components/workspace.tsx) | Keep Profile, Search preferences, and Schedule distinct. Make imported or suggested values editable and show when changes are saved. |
| [Account](web/components/account-menu.tsx) | Open account controls from the avatar on desktop. On phones, show the avatar and account controls at the bottom of the navigation drawer. Keep the theme choice per browser and follow the system by default. |

## Style defaults

Give every page a clear reading order. Keep related facts and controls close
together, and leave more space between groups. Use typography, alignment, and
subtle surface changes to establish hierarchy. Use rounded frames where they
group related content, with quieter dividers inside. Keep the facts people need
for their next decision visible as the layout adapts.

When a list and detail pane work together, give them one frame and aligned
edges on desktop. Size each pane for the information it holds. In the Job inbox,
keep location and pay visible in the list at desktop and phone widths. On a
phone, open details as a separate step and return focus to the selected row
when details close.

On phones, put the logo on the left and an icon-only menu button on the right.
Open the drawer from the right with the current page and queue counts visible.
Close the drawer when navigating with Back or Forward.

Use DM Sans for interface text, the wordmark, and job titles. Set queue
titles at 16px semibold and the selected title at 24–34px bold. Let long
titles wrap, give evidence prose generous line spacing, and put location,
pay, and the primary action close to the title.

On the landing page, use Exo 2 for the wordmark and headings. Use DM Sans
for body copy and controls.

Use predominantly white surfaces in light mode and near-black surfaces in
dark mode. Use forest green for the primary action and a quiet tint for
selection. Use neutral controls for supporting actions and text links for
navigation. Indigo marks keyboard focus and the Submitted badge through
distinct style roles.
Use a consistent set of outline icons beside workspace navigation labels
and for search, filters, and mobile back. Pair View job post with an external-link
icon and use a text label alone for Mark applied. Pair the Submitted checkmark
with its text label. Keep keyboard focus visible and give icon-only controls
accessible names.

The `:root` block in [`styles.css`](web/app/styles.css) holds the shared color,
type, and corner roles. Reuse them across workspace and public pages.

In the inbox, the posting link leads while reviewing an opening. Run search
leads when the inbox is empty.
Restore leads when reviewing a skipped or screened-out opening.
Use Mark applied in the inbox and edit application stages in Applications.
Keep the full job description collapsed by default.

Keep action confirmations and Undo beside the controls that triggered them.
When a job moves out of the current queue, place the confirmation above the
remaining openings. Use the same checkmark and short feedback transition
for successful saves in Settings. Show checked options with a green tint
and keep native control semantics and visible keyboard focus. Show active
filter counts and preserve sort when clearing filters. Use brief motion and
honor reduced-motion preferences.

## Pilot admin

Show Admin in the workspace menu for the pilot admin. Present activity and
usage in one framed table, with separate counts for searches, matches, and
applications and a labeled two-column layout per account on phones. Open
account details under the selected row. Confirm blocking and
unblocking in a dialog with a reason. Use the workspace's appearance, type,
and focus roles.

## Review the changed flow

Use Impeccable for substantial visual changes or design reviews. For a redesign,
compare type, spacing, borders, corner radii, and icons using the same
representative content on the affected page. Preview each direction on a
predominantly white light canvas and a predominantly black dark canvas. Give
primary and secondary accents consistent roles across modes. Record the agreed
direction here and set its values in CSS.
See [INBOX_REDESIGN.md](docs/INBOX_REDESIGN.md) for the inbox comparison
and follow-on work.

Review the changed flow at desktop and phone widths with representative fixture
data. Check its primary action and the loading, empty, or error states affected
by the change. Include matched before and after captures and browser check
results when reviewing a material visual change. Start the app as described in the
[development guide](README.md#develop-and-verify), then run from `web/`:

```sh
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test tests/inbox.spec.ts --grep 'screening verdicts' --trace on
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
preferences.

```sh
cd web
npx playwright install chromium
ROLEWATCH_BROWSER_URL=http://localhost:3039 node tests/capture-inbox.mjs data/inbox-review/baseline
```

Point `ROLEWATCH_BROWSER_URL` at the preview and give it a different output
directory for each comparison. Keep the browser, viewport, and font
environment the same across captures.
