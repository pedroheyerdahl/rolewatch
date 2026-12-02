# Rolewatch frontend design

Make the job seeker's next decision easy to find and keep the evidence close to
it. See [product context](PRODUCT.md) for the audience and workflow.

## Current screens

| Surface | Pattern |
| --- | --- |
| [Job inbox](web/app/job-workspace.tsx) | Keep the queue easy to scan and the selected opening obvious. Put role, company, status, and the actions relevant to that status up front. Keep the screening reason and source links accessible from the detail. Show missing evidence as uncertainty. |
| [Search runs](web/app/jobs-workflow.tsx) | Lead with search status and outcome. Distinguish an empty result from a partial or failed search. Put technical source details behind disclosure. |
| [Settings](web/app/workspace.tsx) | Keep Profile, Search preferences, and Schedule distinct. Make imported or suggested values editable and show when changes are saved. |

## Current visual language

- Use the typography, colors, and shared styles in [`styles.css`](web/app/styles.css).
  Instrument Serif gives major headings character. DM Sans keeps controls, forms,
  and dense job data readable. Use the green accent for primary actions and
  selected states. Pair status color with a text label.
- Group information with alignment, spacing, and dividers. Use panels for distinct
  groups, tags for meaningful states, and labels that help users act. Build with
  representative job titles, company names, and evidence excerpts.
- Follow the existing responsive layout. Keep the selected item, its evidence,
  and its actions reachable on mobile. Preserve visible keyboard focus and use
  the existing button, link, and form patterns.

## Review the changed flow

Use Impeccable for substantial visual changes or design reviews, with this guide
as a reference for the current interface. For a redesign, use the product context
to compare distinct directions with the same content before choosing one.

Open the changed flow at desktop and phone widths. Check the primary action and
the loading, empty, or error states relevant to the change. Use realistic fixture
data and the existing [build and Playwright commands](README.md#develop-and-verify).
