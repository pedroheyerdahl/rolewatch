# Rolewatch inbox redesign

Start with the Job inbox. A job seeker should be able to compare openings,
understand the fit and unanswered questions, and decide what to do next.
Keep the split queue and detail pane on desktop and the open-and-return flow
on phones. Use this screen to establish the visual language for the rest of
Rolewatch. See [the product vision](../PRODUCT.md) and [current design guidance](../DESIGN.md).

## Compare two directions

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

## Implement the chosen direction

- Set the light and dark values in the shared CSS and record the decisions in
  `DESIGN.md`. Review the selected row, status badges, and focus styles on
  their actual backgrounds.
- Reuse the current job card, details, and controls. Keep selection, search
  updates, and application actions with their existing owners. When rules
  change across the inbox, move its layout styles together into a scoped
  CSS module and delete the global rules they replace.
- Treat Applications as the first adjacent screen because it shares the job
  card and detail pane. Check a submitted job in both modes. Use the established
  style roles when Settings or Search runs next changes.

## Review before merging

- Compare the baseline and changed captures, with a note about what improved
  and which files own the changed behavior and styles.
- Walk through a populated inbox, an empty inbox, a details load failure, and
  a partial search. Keep the main action clear and keep evidence available.
  Check that skip, restore, mark applied, and original posting links still
  behave as documented.
- Run the [web build and Playwright checks](../README.md#develop-and-verify).
  Extend an existing test when a change affects behavior it does not cover.

Once the direction ships, keep its durable decisions in `DESIGN.md`.
