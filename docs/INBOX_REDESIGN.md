# Rolewatch UI improvement plan

Start with the Job inbox. A job seeker should be able to compare openings,
understand the fit and unanswered questions, and decide what to do next.
Keep the split queue and detail pane on desktop and the open-and-return flow
on phones. Use this screen to establish the visual language for the rest of
Rolewatch. See [the product vision](../PRODUCT.md) and [current design guidance](../DESIGN.md).

## Inbox design reference

The preview rounds established the framed desktop inbox, the phone
open-and-return flow, and the shared controls now used in Settings. The
durable visual and interaction decisions are in [DESIGN.md](../DESIGN.md).
Reuse the existing queue, job details, and CSS roles when extending them.

### Review inbox changes

- Capture the same fictional jobs and viewports in both themes. Include the
  long title with unknown pay and eligibility and the selected Submitted
  application. Use the [inbox review command](../DESIGN.md#capture-the-inbox).
- Walk through a populated inbox, an empty inbox, a details load failure, and
  a partial search. Keep the main action clear and keep evidence available.
  Check that skip, restore, mark applied, and original posting links still
  behave as documented.
- Check the first paint, system default, and saved theme after reload. Check
  focus, hover, and selected states in both modes.
- Run the [web build and Playwright checks](../README.md#develop-and-verify).
  Extend an existing test when a change affects behavior it does not cover.

## Further work

1. **Loading and feedback.** Review slow inbox and detail requests. Preserve
   useful content while results refresh and give loading and retry states a
   clear place in the layout. Use a skeleton where it prevents a noticeable
   layout jump.
2. **Onboarding and Search runs.** Carry the shared styles into first-run
   onboarding and Search runs as those screens change. Preserve the distinction
   between an empty result, a partial result, and a failed search. Keep source
   details available on demand and keep live result refresh with the inbox.
3. **Application follow-up and outcomes.** Make it easy to see which active
   applications need attention. Show status history so the user can tell which
   jobs they skipped, which reached interviews or offers, and where rejections
   occurred. Replace the Stats and trends placeholder once that history is
   useful enough to summarize.

## Daily new-match digest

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
