# Rolewatch frontend design

Make the job seeker's next decision easy to find and keep the evidence close to
it. See [product context](PRODUCT.md) for the audience and workflow.

## Current screens

| Surface | Pattern |
| --- | --- |
| [Landing page](web/app/(landing)/page.tsx) | The landing page at `/` introduces AI search and matching. Silent walkthroughs show first search setup, application tracking, and Stats & Trends. A diagram shows how indexed openings are matched to a profile and reach the inbox. |
| [Signed-out preview](web/app/(public)/preview/guest-preview.tsx) | Ask one question per step: start from a résumé or job titles, then country and work setup, then optional pay. Show the best matches without posting links, flag unclear locations in the card, and keep the signup box below them. Clicking a match moves focus to that box. |
| [Sign-in](web/app/(public)/sign-in/page.tsx) | Offer one button per configured social provider and a **Continue with email** action. Keep invitation and sign-in errors near the relevant form or actions. After sign-in, open the workspace at `/inbox`. |
| [Job inbox](web/components/job-workspace.tsx) | Keep the queue and selected job side by side on desktop. On a phone, let people open details and return to the queue. Keep role, company, status, and relevant actions easy to scan. Show the screening reason, source links, and missing evidence in the details. |
| [Matching status](web/components/matching-status.tsx) | One line at the top of the inbox says when matching last updated and how many jobs are new since the previous visit. It opens a short panel with what was checked, when the next check runs, and any delay in plain words. Users never see runs; Admin has separate Index crawls and Matching passes tabs. |
| [First search](web/components/first-search.tsx) | Show one setup action at a time and keep progress in view. Reuse résumé import and manual profile entry. Ask for target work and residence in guided Search preferences. Let users set pay preferences there if they want. Show the first matches' progress in the inbox; a first search that runs late is retried at the next index refresh. An inbox that never had a match says what was checked and offers the one change most likely to let jobs through, from the setting that screened out the most. |
| [Applications, Skipped and Screened out](web/components/job-workspace.tsx) | Reuse the inbox queue and detail layout. Show each queue's own actions: Skip or Restore, and status changes for applications. A restored job keeps its original screening notes in a collapsed section. |
| [Stats & Trends](web/components/stats-trends.tsx) | Offer an Applications tab and a Skills tab with a period choice. Say when applications are undated or have no saved description instead of hiding them. |
| [Companies](web/components/company-settings.tsx) | Keep companies to cover and companies to avoid in two lists with the same row layout and an add field above each. Each company to cover says in one line how far Rolewatch covers it, and asks for the careers page only when it could not find one. Changes apply right away, without a save button. |
| [Settings](web/components/workspace.tsx) | Keep Profile and Search preferences distinct. Make imported or suggested values editable and show when changes are saved. |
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

In the inbox, the posting link leads while reviewing an opening.
Restore leads when reviewing a skipped or screened-out opening.
After the posting opens, show the confirmation bar directly below View job
post and Skip, before the rest of the job details.
Keep Mark applied available when the question is absent. Edit application
stages in Applications.
Keep the full job description collapsed by default.

Keep action confirmations and Undo beside the controls that triggered them.
When a job moves out of the current queue, place the confirmation above the
remaining openings. Use the same checkmark and short feedback transition
for successful saves in Settings. Use [WorkspaceSelect](web/components/workspace-select.tsx)
for single-choice dropdowns. Show the selected option with a green tint and
keep the field name, selected value, and keyboard focus accessible. Show active
filter counts and preserve sort when clearing filters. Use brief motion and
honor reduced-motion preferences.

## Localization

Every page is available in English, Portuguese and Spanish, and the build fails
on a missing translation. Write the English text as the key and give a
`[pt-BR, es]` pair in the area's message catalog in `web/lib`, then read it with
`useT`. Put terms that several screens share in
[domain-messages.ts](web/lib/domain-messages.ts) and spread them into each
catalog. Show server text with `ErrorAlert`, which translates
known API messages. The language choice lives in the locale cookie.

## Admin

Show **Admin** in the workspace menu for the operator. Present activity and
usage in one framed table, with counts for searches, matches, posts opened,
applications, and skips. Count each opened post once across application decisions.
Mute blocked account rows and label them inline. On phones, use a labeled
two-column layout per account.
Open account details under the selected row. Confirm blocking and
unblocking in a dialog with a reason. Use the workspace's appearance, type,
and focus roles.

## Review the changed flow

Use Impeccable for substantial visual changes or design reviews. For a redesign,
compare type, spacing, borders, corner radii, and icons using the same
representative content on the affected page. Preview each direction on a
predominantly white light canvas and a predominantly black dark canvas. Give
primary and secondary accents consistent roles across modes. Record the agreed
direction here and set its values in CSS.
See the [inbox backlog](PRODUCT.md#inbox-backlog) for open proposals.

Review the changed flow at desktop and phone widths with representative fixture
data. Check its primary action and the loading, empty, or error states affected
by the change. Include matched before and after captures and browser check
results when reviewing a material visual change. See the development guide for
[browser checks](docs/DEVELOPMENT.md#browser-checks) and
[inbox captures](docs/DEVELOPMENT.md#capture-the-inbox).
