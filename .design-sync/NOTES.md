# Design sync notes

Rolewatch's "design system" is the Next.js app in `web/`: global CSS roles in
`web/app/styles.css` plus the presentational components in `web/components/`.
There is no Storybook and no package build.

## How the build is wired

- Entry: `web/components/design-system.ts` (`cfg.entry`) re-exports the
  presentational components and imports the shared stylesheets
  (`app/styles.css`, `workspace.css`, `jobs.css`, `settings.css`, `stats.css`).
  The app never imports it. Add a component to the design system by exporting
  it there AND adding it to `cfg.componentSrcMap` (no `.d.ts` tree, so the map
  is the component list).
- `web/package.json` `"types": "components/design-system.ts"` exists only so the
  converter's ts-morph pass resolves real props. Remove it and every `.d.ts`
  falls back to `[key: string]: unknown`.
- `web/components/design-system-env.ts` defines `globalThis.process.env`:
  bundled `next/link` reads `process.env.__NEXT_*` at module load and throws
  `process is not defined` outside Next. It must stay the entry's first import.
- `.design-sync/tsconfig.json` maps `/icon.svg` (a `url()` in styles.css) to
  `web/public/icon.svg` so esbuild can inline it. Any new root-absolute
  `url('/…')` in the shared CSS needs a mapping there or the build fails with
  `Could not resolve "/…"`.
- Data-bound screens (JobWorkspace, SearchRuns, SearchPreferences, StatsTrends,
  PilotAdmin, ProfileEditor, SearchSchedule, CompanySettings, Workspace,
  ScreeningFeedback, ResumeImport) are left out: they need react-query + the API.
- React 19 is vendored (`_vendor/react.js`); next/link renders as a plain anchor.
- Toolchain: node 26, playwright 1.65.2 (chromium build 1255, already cached).

## Previews

- Components only look right inside their app wrapper classes; previews copy
  the app's wrapper markup (e.g. `.workspace > .jobs-list` for JobCard,
  `.preferences-tag-grid > .preferences-tag-field` for TagInput, `.runs-page`
  for finished RunProgress rows).
- RunProgress rows start expanded only when `onCancel` is passed (active runs);
  finished runs render collapsed, which is the real default.

- `.workspace` has a fixed clamp() height: detail-pane previews (JobDate,
  JobFacts) set `height: auto` and use `.workspace > aside.job-detail >
  .job-detail-content`. EvidenceQuote sits in `.job-detail >
  section.screening-decision`; FeedbackCheck in `.notice.job-action-feedback`.
- Popup, JobFacet, AccountMenu and WorkHistory have no `open` prop: previews
  set `open` on their `<details>` in a cell-scoped useEffect and reserve height
  (`.popup-panel` is absolutely positioned; `.account-panel` opens upward).
  Popup needs a flex parent (`.application-actions`, `.jobs-filters`) or its
  summary stretches. `.language-switch` is styled only in landing.css, so it
  is not used.
- WorkspaceDialog calls showModal() on mount: card is `single` at 720x520.
- WorkspaceIcon AllIcons grid is wider than a grid cell: card is `column`.
- ApplicationFlow's full report is ~750px tall: card is `column` at 900x1000. Its fixture
  follows server/rolewatch/application_stats.py (outcomes Active, Rejected,
  Declined, Unknown; stages from STAGE_GROUPS).
- WorkspaceSidebar: the 900px capture width trips the <=1050px query and
  `.app-sidebar` is 100dvh tall, so the preview sets `--sidebar-width: 224px`
  and a scoped style for `height: auto`. Mobile drawer and collapsed states are
  not shown.
- StatusBadge renders nothing for a plain "Not applied yet" match.

## Known render warns

## Re-sync risks

- Fixtures in previews mirror `web/lib/types.ts` (JobRow, Run, …). A type
  change there can silently make a preview stale; check the sheets.
- The entry file and componentSrcMap must be kept in step by hand.
- ApplicationFlow's fixture mirrors server stage/outcome labels; WorkspaceSidebar's
  preview overrides `.app-sidebar` sizing. Both drift if that CSS or server
  grouping changes.
- Only light mode was graded.
- Component READMEs carry no `## Examples`: the converter extracts examples
  only from `export const X = …` previews, and ours use `export function`. The
  conventions header points the design agent at `preview.html` instead.
  Converting previews to `export const` would add examples (follow-up).
- tokens.json/tokens.css hold only radius, font and shadow tokens: the colors are
  `light-dark()` values the token page can't read. They ship in bundle.css.
