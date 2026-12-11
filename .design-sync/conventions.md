## Building with Rolewatch

Rolewatch is a job-search workspace. Its look comes from **global CSS on plain
HTML elements and app class names**, plus a small set of React components on
`window.Rolewatch`. No provider is needed: link the stylesheet and render.

### Setup

- Light and dark come from `light-dark()` tokens and follow the OS. To force
  one, set `document.documentElement.dataset.appearance = 'light'` (or `'dark'`).
- The font is DM Sans (`--font-ui`), loaded from Google Fonts by the stylesheet.
- Components render like the app only inside their app wrappers. Copy the
  wrapper from the component's `components/<Name>/preview.html`. For example, put `JobCard` rows
  in `<div className="workspace"><section className="jobs-list">`, with the list as
  the only child so the frame grows to fit,
  and `TagList` in `.preferences-tag-grid > .preferences-tag-field`.
- Components take plain data objects (`JobRow`, `Run`, `ApplicationReport`, …).
  `components/index.d.ts` names these types but doesn't define them. Each
  `components/<Name>/preview.html` script builds complete, realistic objects
  (for example, the `JobRow` fields `title`, `company`, `location`, `salary`,
  `status`, `posted_at`, `fit`). Copy their shape.

### Styling idiom

Style with **native elements first**, then the app classes, then `var(--token)`.

- `<button>` is the primary action: forest green (`--accent`), `--radius-button`.
  Use `className="quiet"` for a secondary action (outlined, `--surface`).
  Use `className="button-link"` to style an `<a>` as a button.
- `<input>` and `<textarea>` use `--control-line` and `--radius-input`.
  Use `WorkspaceSelect` for single-choice dropdowns.
- Messages: `<p className="notice">` for success or info (green tint),
  `<div className="error" role="alert">` for failures. `RetryAlert` and
  `SavedNotice` wrap these.
- Status pills: `<span className="tag rejected">`. The second class is the
  status, one of `submitted`, `interviewing`, `offer`, `rejected`,
  `needs-review`, `restored`, `skipped`, `closed` or `declined`. Prefer
  `StatusBadge` when you have a `JobRow`.
- Icons: `<WorkspaceIcon name="search" />` (16px outline icons that follow `currentColor`).

Tokens are declared in the `:root` block of `components/bundle.css`. Colors use
`light-dark()`, so only radius, font and shadow tokens appear in `tokens.css`
and `tokens.json`. Always use `var(--name)`:

| Role | Tokens |
| --- | --- |
| Surfaces | `--canvas`, `--surface`, `--sidebar`, `--hover-surface`, `--accent-surface` |
| Text, lines | `--ink`, `--muted`, `--line`, `--control-line`, `--focus` |
| Accent | `--accent`, `--on-accent`, `--nav-current-surface`, `--nav-current-ink` |
| Feedback | `--error-surface`, `--error-ink`, `--uncertain-surface`, `--uncertain-ink` |
| Type | `--font-ui`, `--text-small` 12, `--text-meta` 13, `--text-control` 14, `--text-body` 15 |
| Corners | `--radius-chip`, `--radius-input`, `--radius-button`, `--radius-tile`, `--radius-panel`, `--radius-frame`, `--radius-badge` |
| Elevation | `--shadow-menu`, `--shadow-dialog`, `--backdrop` |

Use white (`--canvas`) pages and group related content in rounded frames
(`1px solid var(--line)`, `--radius-frame`). Keep green for the primary action
and the selection tint. Indigo (`--focus`) is only for keyboard focus.

### Where the truth lives

Before styling, read `components/bundle.css` for token values and the class
vocabulary. Props are in `components/index.d.ts` and
`components/<Name>/README.md`. Working compositions and data are in
`components/<Name>/preview.html`.

### Example

```jsx
const { JobCard, RetryAlert } = window.Rolewatch;

<div style={{ maxWidth: 720 }}>
  {/* .workspace grows to fit only when the list is its only child. */}
  <div className="workspace">
    <section className="jobs-list" aria-label="Inbox">
      <JobCard job={job} selected applicationView={false} onOpen={() => {}} />
    </section>
  </div>
  <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
    <button>Mark applied</button>
    <button className="quiet">Edit preferences</button>
  </div>
  <RetryAlert error="Could not load this job." onRetry={() => {}} />
</div>
```
