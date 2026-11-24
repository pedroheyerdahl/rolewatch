# Rolewatch design direction

## Run locally

From the repository root, serve the prototype and open [Job inbox](http://127.0.0.1:4178/).

```sh
python3 -m http.server 4178 --bind 127.0.0.1 --directory prototypes/job-inbox
```

To run the decision tests against that server, open a second terminal at the repository root.

```sh
npm ci --prefix web
(cd web && npx playwright install chromium)
node --test prototypes/job-inbox/tests/decisions.test.cjs
```

For a different port, set `ROLEWATCH_PREVIEW_URL` to the server's address when running the tests.

## Current prototype

Job inbox contains every role awaiting a decision. The Status filter narrows that list to ready, needs a closer look, or restored. Undecided roles stay in the inbox. Applications, skips, and automatic exclusions have their own destinations. Search health appears beside Run search.

**Search brief** captures the country the user will work from, explicit work authorizations, employer headquarters preference, minimum and target pay in USD, target titles, desired work and exclusions. Country, region and worldwide coverage use the same residence. Additional authorization checks an explicit posting requirement. A published maximum below the minimum screens out a role. Unknown geography or pay remains reviewable. A previously saved prototype salary reference is converted to its former effective cutoff. **Résumé & skills** reads local PDF, DOCX or TXT files and allows the user to review extracted skills or add their own. Sample ordering combines title and work matches, listed skill overlap, employer preference, and target pay. Missing skills alone do not screen out a job.

**Skip** opens an optional reason dropdown before confirmation. Cancel keeps the role in the inbox. **Restore to inbox** offers a one-click action and a dropdown for an optional reason. The role retains its decision, timestamp, and the evidence visible at the time. Screening feedback separates skipped suggestions, restored automated exclusions, and reversals of personal skips. A reason can be edited and Undo rolls back the decision and its feedback together. This preview collects examples for review. It does not update the live matcher.

### Next walkthrough

1. Filter the inbox to roles that need a closer look, then return to all inbox roles.
2. Skip a role because of employer headquarters. Find the reason in Screening feedback, then undo it.
3. Restore a role that was screened out for pay. Compare that case with a personal skip you reversed.
4. Add another work authorization and inspect a role that still requires local residence. Switch pay periods and confirm the same annual threshold.
5. Import a résumé, add a missing skill and inspect the overlap shown on a posting.

## First iteration and research

This is a prototype for discussion. The choices below are hypotheses to test with Pedro, not findings from observed usability sessions. The prototype uses example data and interactions to explore a possible interface. Production support must be verified separately before adopting a control or behavior.

## What the current interface makes hard

- Jobs, Search criteria, Profile, and Baseline carry equal navigation weight, although they serve different moments in the search. “Baseline” describes an evaluation method without explaining what decision it supports.
- Review actions share space with application status and external links. Opening an employer's posting and recording a submitted application need distinct meanings.
- Search criteria mixes desired work and constraints, while experience sits elsewhere. The current salary help calls the reference a guide, although a comparable published annual maximum below 75% of that reference triggers screening. Brazil eligibility is fixed in the current implementation.
- The latest search displays operational details above the job list. Failures and freshness matter, but a successful run should leave room for reviewing jobs.

## Design hypotheses

1. **Organize around tasks.** Place Job inbox, Applications, Screened out, and Skipped in the sidebar, with Search setup beneath them. The inbox answers what to review now. Applications tracks submitted and later stages. Screened out makes automated decisions inspectable and reversible. Skipped makes the user's own decisions recoverable. Linear's triage view is a useful reference for giving incoming work a clear review stage. [Linear Triage](https://linear.app/docs/triage)
2. **Keep context alongside action.** A split list and detail view keeps the next role visible while showing the posting, pay, location, explanation, uncertainties, and relevant evidence. Open posting, mark submitted, skip, and restore have distinct labels. Simplify explains why it recommended a role and distinguishes opening an application from recording one already submitted. [Simplify Job Matches](https://help.simplify.jobs/articles/2166608-use-your-job-matches)
3. **Group setup, keep meanings distinct.** Search setup contains preferences, experience, and activity. Desired roles and work, avoided work, compensation, and location rules belong under preferences. Résumé, languages, and saved experience belong under experience. Search activity contains the latest run and source failures. A user's search filters should be clearly temporary, while saved preferences affect subsequent matching. [Simplify Match Preferences](https://help.simplify.jobs/articles/7272801-set-your-job-match-preferences)
4. **Explain remote eligibility in the job.** Show the stated hiring location and uncertainty near the decision, and explain how Brazil is treated in setup. Wellfound distinguishes the employer's headquarters from locations eligible for remote hiring, a distinction worth preserving. [Wellfound remote search](https://help.wellfound.com/article/762-remote-job-search-filters)
5. **Explain ordering in context.** “Ranking history” sits beside the inbox sort control. It describes the use of past applications and skips, the measured sample, and what the result covers. It is an insight into ranking, not a claim that every screening decision is correct.
6. **Make recovery easy.** Provide a clear restore action for screened-out roles and undo immediately after a skip. Application status and stage should be visible in Applications. Teal's tracker offers sortable fields and status grouping as references for managing an application pipeline. [Teal dashboard](https://help.tealhq.com/en/articles/9524944-exploring-the-dashboard)

## Priority controls to evaluate

- Inbox search, location and status filters, a visible way to clear them, and Recommended / Newest ordering.
- A job's posting link, location and compensation, screening explanation and evidence, uncertainties, skip, and a separate way to record submission.
- Screened-out reason and restore. Skipped history and undo or restore.
- Search setup for target roles, desired and avoided work, compensation, the current Brazil rule, résumé, saved experience, and languages.
- Search activity with last run time, run state, source failures, and a manual search action. Show failure details only when present.

The prototype uses fictional postings and local browser storage. The ranking panel uses a read-only aggregate snapshot from November 23 (97 applications and 109 explicit skips). The live service configures scheduled searches through the environment. The schedule editor and source retry are simulated here. The current production interface already has title, location, status, and date facets, screening restore, a manual search, and a run-details view. Its ranking uses past decisions, while the baseline reports a historical pairwise measure.

## What would change this design

A single combined setup form would shorten onboarding, but returning to fix one experience fact would mean searching through pay and role criteria. Two named tabs keep those edits easy to find. Welcome to the Jungle also makes preferences editable from matches, which informed the shortcut beside posting evidence. [Welcome to the Jungle candidate guide](https://help.welcometothejungle.com/en/how-to-get-started-on-welcome-to-the-jungle-as-a-candidate)

Monitor two different questions. “Did my search work?” needs a last-check time and an actionable source error. “Is it finding roles I want?” needs posting evidence and ranking history. A partial search can be healthy enough to review its results. A successful collection can still produce poor matches. The two states should stay independently discoverable.

Watch whether Skipped gets used as a destination. If recovery is rare and Undo handles most mistakes, move Skipped into a secondary history menu.

Before adopting the design, check parity for imported or incomplete application statuses, original screening evidence after restore, URL-preserved filter combinations, résumé file import and removal review, and running or queued searches. The prototype samples the main journeys. These production details need their own acceptance checks.

## Usability test

Ask Pedro to perform these tasks without describing where the controls are. Record the path, hesitation, errors, and what he expects to happen. Success signals are hypotheses for observation, not validated results.

| Task | Success signal |
| --- | --- |
| Find a recent role and decide whether to open its posting | Locates and reads a role, identifies pay and Brazil eligibility, and understands that opening the employer site does not record a submission |
| Find a role excluded for location and restore it | Finds Screened out, explains the reason using its evidence, restores it, and knows where it went |
| Skip a role by mistake | Finds undo or the Skipped view and returns the role to review |
| Change desired work without changing a temporary filter | Finds Search setup, edits preferences, and understands when saved changes affect searches |
| Correct a résumé fact | Finds experience under setup and can explain what will be used for matching |
| Explain the recommended order and switch to newest | Finds the sort control and ranking history, and understands the historical measure's scope |
| Check whether the last search missed a source | Finds search activity, identifies the failed source, and understands whether a new search can be run |

Test the same tasks at desktop and narrow widths, including keyboard-only navigation and visible focus. Ask which labels felt unclear and what information was missing before deciding on changes to the production interface.
