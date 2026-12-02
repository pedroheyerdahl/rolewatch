# Rolewatch UI improvement plan

Start with the Job inbox. A job seeker should be able to compare openings,
understand the fit and unanswered questions, and decide what to do next.
Keep the split queue and detail pane on desktop and the open-and-return flow
on phones. Use this screen to establish the visual language for the rest of
Rolewatch. See [the product vision](../PRODUCT.md) and [current design guidance](../DESIGN.md).

## 1. Compare and refine the inbox

1. Capture the current app with the [inbox review command](../DESIGN.md#capture-the-inbox).
   The fixture includes a strong match, a long title with unconfirmed pay and
   eligibility, and a submitted application. Use those same jobs, actions,
   and viewports for every direction.
2. Prepare two working previews in separate worktrees. Explore flatter rows
   with dividers in one and a framed workspace with a distinct detail pane in
   the other. Give each a predominantly white light mode and a near-black
   dark mode. Use primary and secondary accents for specific roles in both.
3. Review the captures side by side, then open the previews to try the phone
   flow and click through a few decisions. Choose one direction before
   applying it across the app.

| Decision | What to look for |
| --- | --- |
| Hierarchy and density | The eye goes to the role and company first. Location, pay, and status line up well enough to compare. A long title stays readable. |
| Framing and spacing | The queue and details read as parts of one workspace. Borders, corner radii, and spacing distinguish the levels that matter. |
| Type and icons | The type scale works for a quick scan and for reading evidence. Icons share a consistent size and weight and help users recognize actions. |
| Accent and state | Selection, focus, and primary actions are easy to find in both modes. Status keeps its text label, and muted text stays readable. |
| Phone use | Open details, reach the main action, and return to the originating card. Check touch targets, keyboard focus, and narrow widths with real content lengths. |

Use [Impeccable](https://impeccable.style/) for a visual critique of the
working previews. Ask the reviewer to identify the few changes that would
most improve scanning or decision-making. Use the rendered previews to
make the direction decision.

The initial comparison settled the starting point: the rounded workspace and
separate detail pane from Framed, with the DM Sans wordmark and title scale
from Flat. Use that inbox as the reference for further comparisons.

Run focused comparisons in this order:

1. **Layout.** The inbox uses the reference split with location and pay
   aligned across queue rows. The selected opening has the wider pane.
2. **Icons.** Use outline icons with workspace navigation labels and the
   search, filters, and mobile back controls. A checkmark reinforces the
   Submitted badge. Use text alone for View job description and Mark applied.
3. **Type.** Use smaller, semibold queue titles and a larger, bold detail
   title. Give evidence prose more line spacing.
4. **Accents.** Use forest green for primary actions and selection, and
   indigo for keyboard focus and Submitted. Use neutral controls for
   supporting actions.

## 2. Implement the chosen direction

- Set the light and dark values in the shared CSS and record the decisions in
  `DESIGN.md`. Review the selected row, status badges, and focus styles on
  their actual backgrounds.
- Default to the system color preference and let the user choose light or dark.
  Remember the choice across reloads and apply it before the first paint.
- Standardize the icons for actions such as search, closing details, and opening
  the original posting. Use consistent size and weight and keep accessible names
  on icon-only controls.
- Reuse the current job card, details, and controls. Keep selection, search
  updates, and application actions with their existing owners. When rules
  change across the inbox, move its layout styles together into a scoped
  CSS module and delete the global rules they replace.
- Treat Applications as the first adjacent screen because it shares the job
  card and detail pane. Check a submitted job in both modes. Use the established
  style roles when Settings or Search runs next changes.

### Review before merging

- Compare the baseline and changed captures, with a note about what improved
  and which files own the changed behavior and styles.
- Walk through a populated inbox, an empty inbox, a details load failure, and
  a partial search. Keep the main action clear and keep evidence available.
  Check that skip, restore, mark applied, and original posting links still
  behave as documented.
- Check the first paint, system default, and saved theme after reload. Check
  focus, hover, and selected states in both modes.
- Run the [web build and Playwright checks](../README.md#develop-and-verify).
  Extend an existing test when a change affects behavior it does not cover.

## 3. Refine the daily workflows

1. **Loading and feedback.** Review slow inbox and detail requests. Preserve
   useful content while results refresh and give loading and retry states a
   clear place in the layout. Use a skeleton where it prevents a noticeable
   layout jump. Keep skip, restore, and Undo feedback close to the action.
   Use short transitions where they help people follow a change and respect
   reduced-motion preferences.
2. **Setup and Search runs.** Extend the chosen visual language across Profile,
   Search preferences, Schedule, and first-run onboarding. For the hosted
   workspace, use the Account menu for signed-in identity, theme, and logout.
   When changing Search runs, give run history its own
   screen and keep live result refresh with the inbox. Preserve the distinction
   between an empty result, a partial result, and a failed search. Keep source
   details available on demand.
3. **Application follow-up and outcomes.** Make it easy to see which active
   applications need attention. Show status history so the user can tell which
   jobs they skipped, which reached interviews or offers, and where rejections
   occurred. Use recorded stages and dates to build a summary once the history
   is useful on individual applications.

## 4. Add a daily new-match digest

Let users opt in to a daily email with newly verified matches and a link back
to the inbox. Review the existing digest prototype before choosing the delivery
path. Use each workspace's time zone and notification preferences to schedule
delivery. Send only when there are new matches, and verify that opt-out and
workspace isolation hold and retries avoid duplicate delivery.

## Existing flows to preserve

The app already has a [workspace sidebar](../web/app/workspace-sidebar.tsx),
separate [Settings tabs](../web/app/workspace.tsx), a dismissible
[first-run checklist](../web/app/onboarding-checklist.tsx), and
[grouped source issues](../web/tests/runs.spec.mjs) with technical details
available on demand. Keep these flows in the regression checks as the design
changes. Use [screening feedback](../web/app/screening-feedback.tsx) for review of
individual screening decisions. Application history serves the separate job
of tracking hiring outcomes.

As the work lands, keep the durable visual decisions in `DESIGN.md` and update
this plan to show the work still open.
