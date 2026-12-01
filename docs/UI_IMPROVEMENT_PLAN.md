# Rolewatch UI improvement plan

Help someone confirm what they want, run a search, and make their first job decision from the evidence Rolewatch found. Ship Setup, first-run guidance, and clearer search outcomes together. Scope an email digest next so people can return when roles are ready to review. Finish with visual polish.

Keep the current Next.js and React app, URL navigation, and CSS tokens. Use the existing screens and data flows, and extract components where the work gives them a clear responsibility. [Architecture](ARCHITECTURE.md)

## 1. Setup and the first search

Setup gives the checklist stable destinations, and discovery status tells the inbox when to show progress, results, or a retry.

### Give Setup one home

- [x] Group the sidebar into **Work** (Job inbox, Applications, Screened out, Skipped), **Setup** (one entry), and **Insights** (Search runs, Screening feedback, Ranking history). Keep the inbox shortcut to Ranking history. Use accessible group labels and mark the active destination. Keep Sign out in the footer when authentication is enabled.
- [x] Open Setup on **Search brief** and provide tabs for **Search brief**, **Résumé & skills**, and **Schedule**. Keep the existing `?view=criteria` and `?view=profile` links and use `?view=schedule` for Schedule. Move the schedule form out of Search runs and leave a **Manage schedule** link there. Show the current schedule or its paused state alongside the form and label the existing São Paulo time zone.
- [x] Extract the sidebar and schedule as part of the move. Reuse the current link handling, focus behavior, and schedule API. Update the README when the navigation ships.

### Show what the search accomplished

- [x] On Search runs, distinguish queued, collecting, screening, ready, partial, and failed. Make the next step clear. A completed search can find zero reviewable roles. For partial results, explain what was missed and point to any roles available to review. Offer **Run search** again after a failure.
- [x] Group source failures by category in run details. Recognize rate limits (HTTP 429), temporary unavailability (5xx, timeout, connection errors), blocked access (403), and missing sources (404/410) from recognizable HTTP errors and exception text. Use a generic summary for unknown failures. Keep the per-source technical details expandable and use worker logs for stack traces. If rate limits recur, investigate the worker's collection behavior.
- [x] Preserve the lightweight `/api/runs/latest` polling path. Give the inbox the latest discovery search's status so a newer link import or re-screening run cannot obscure it. Keep detailed receipts on Search runs.

### Guide users from setup to review

- [x] Show a checklist in the Job inbox after its data loads. Keep it visible while incomplete and let the user dismiss it. Persist completion and dismissal per workspace so returning users can resume where they left off. Link each setup step to its tab and point to the existing **Run search** action.

| Step | Completion |
| --- | --- |
| Confirm your search brief | The workspace has a saved brief. Fresh accounts receive default titles from the API before saving, and a valid brief can have an empty title list. Saving the defaults counts as confirmation. |
| Add profile evidence | The profile has saved facts available for matching. Users can import and confirm résumé facts or add evidence manually. |
| Complete a search | A real discovery run (`kind=search`) finishes successfully. A partial run counts when at least one source was checked successfully. A completed search can qualify even with zero roles. Demo runs, link imports, board refreshes, and re-screening do not qualify. |

- [x] Read the checklist state from the workspace's persisted data and expose only the fields the inbox needs. Refresh the state on return from Setup and update search progress through the existing polling flow. Check for qualifying searches independently of the latest run and the bounded run-history list.
- [x] When jobs are ready, guide users to open a role and review its evidence. When the inbox is empty, distinguish active screening, a completed search with zero reviewable roles, and results hidden by filters. Let users clear filters directly from the filtered empty state. Keep search failure and recovery visible even after onboarding ends.

**Acceptance checks**

- Setup links, tabs, schedule save and pause, and Sign out work in their intended modes. Verify that `?view=activity` still opens Search runs. Check keyboard navigation, active states, and the nav on mobile.
- Fresh and returning workspaces show accurate progress. Cover saving the default brief, manual evidence, dismissal on reload, and checklist completion. A queued or failed search keeps the step open. Cover partial results and a successful search with zero roles.
- The runs view shows plain-language source failures with raw details available. Cover 429, 403, 404/410, 5xx, timeout, and an unknown error. Test that an import or re-screen leaves the first-search state intact and that job queues continue to refresh during active work without loading full run history.

## 2. Email digest for newly reviewable roles

Scope delivery around one opt-in daily digest under **Setup** for hosted accounts. Work through the worker and workspace data before choosing the email provider or delivery mechanism.

- [ ] Use the first time a role becomes reviewable in a workspace as the notification event. The run's `matches` count measures assessments, so a later re-screen can count the same role again. Use the canonical job identity and current review state when assembling the digest. Include only roles still available for review and skip empty digests.
- [ ] Store opt-in and delivery state per workspace. Resolve and verify the recipient from the WorkOS account through a server-side path the worker can use. Define the digest time zone and a durable delivery identity before shipping. Use that identity to make retries safe across worker restarts and provider timeouts.
- [ ] Show the verified destination and the opt-in control in Setup.

**Acceptance checks**

- Opt-in and opt-out persist and workspaces stay isolated. The first digest includes roles that become reviewable after opt-in. Subsequent digests exclude roles already sent or since removed from review.
- Worker retries, re-screening, and repeated collection of the same role avoid duplicate sends. Verify with a stubbed provider, including a failed send followed by retry.

## 3. Visual polish

- [ ] Improve loading states where users wait for a list or selected role. Use lightweight skeletons during loading, keep accessible status text, and distinguish loading from the prompt to select a role.
- [ ] Standardize functional icons and focus states where they help users scan and act. Keep the existing brand mark. Use short transitions where they clarify a state change and respect reduced-motion preferences.
- [ ] Add dark mode using semantic CSS variables. Follow the system preference by default and persist a manual override. Apply the preference before first paint and check text, status tags, and keyboard focus in both themes.

**Acceptance checks**

- Check inbox, role detail, and Setup at desktop and mobile widths. Verify contrast, keyboard focus, reduced motion, theme persistence, and initial rendering with a saved theme.

## Verification

Use the existing Playwright suite for user-facing behavior and backend tests for persisted status, search milestones, and delivery. Run the production build, which includes TypeScript checks, and follow the [repository test instructions](../README.md#develop-and-verify) for a disposable database and browser fixtures.
