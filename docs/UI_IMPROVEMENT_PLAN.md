# Rolewatch UI improvement plan

Help someone confirm what they want, run a search, and make their first job decision from the evidence Rolewatch found. Ship Settings, guided onboarding, and clearer search outcomes together. Scope an email digest next so people can return when roles are ready to review. Finish with visual polish.

Keep the current Next.js and React app, URL navigation, and CSS tokens. Use the existing screens and data flows, and extract components where the work gives them a clear responsibility. [Architecture](ARCHITECTURE.md)

## 1. Settings and the first search

Settings gives onboarding stable destinations, and discovery status tells the inbox when to show progress, results, or a retry.

### Put search preferences in Settings

- [x] Put Job inbox, Applications, Screened out, and Skipped directly in the sidebar, with **Settings** at the bottom. Link to Search runs from the inbox status and Schedule, and to Screening feedback from the Screened out and Skipped queues. Use a direct route for ranking diagnostics. Keep Sign out in the footer when authentication is enabled.
- [x] Place Settings at the bottom of the desktop sidebar. Use three pages: **Profile** for résumé import and experience, **Search preferences** for targets, filters, pay and companies, and **Schedule** for runs. Schedule in São Paulo with daily times, weekly days, an interval with an explicit first search, a one-time calendar date, or a five-field cron expression with a next-run preview.
- [x] Extract the sidebar and schedule as part of the move. Reuse the current link handling, focus behavior, and schedule API. Update the README when the navigation ships.
- [x] Let users choose employer headquarters with a searchable dropdown. Start at Anywhere. Group options into regions, subregions, and countries. Let users select multiple locations and include them, exclude them, or prioritize employers outside them. Preserve previous location choices on upgrade. A job with unconfirmed headquarters stays reviewable.
- [x] Keep Companies to watch and Companies to block under Search preferences, saved per workspace. A headquarters rule uses company evidence even when a company has never been seen before.
- [x] Ask the configured model to suggest job titles and target responsibilities from the saved profile and an optional prompt. Let users edit the results and explicitly save the brief that discovery and screening use. Fresh profiles start with blank targets.
- [x] Offer multi-select employment types, including full-time, part-time and contract. Allow users to exclude posting languages and openings that explicitly require local payroll in their country of residence. Start with each filter off. Use published evidence where available and keep jobs with missing data reviewable. Use the existing assessment for local payroll evidence.
- [x] Use saved residence for Exa board search localization and verification of supported employer boards.

Upwork’s Client location dropdown supports multiple regions and countries. Jobgether uses the candidate’s country for remote eligibility, and LinkedIn has a separate employment type filter. Rolewatch combines those patterns in Search preferences. Résumé import fills editable work history, skills, education, certifications and languages. Greenhouse Quick Apply also lets candidates review and edit the fields filled after upload. [Upwork job search](https://www.upwork.com/nx/search/jobs) · [Jobgether location](https://jobgether.com/faq/answer/how-does-jobgether-use-my-location-to-show-remote-jobs) · [LinkedIn job filters](https://www.linkedin.com/help/linkedin/answer/a507441/filter-and-sort-job-search-results) · [Greenhouse Quick Apply](https://support.greenhouse.io/hc/en-us/articles/35746094035099-MyGreenhouse-Quick-Apply)

#### Remaining defaults to make user-owned

- [ ] Replace the built-in Brazil residence and $108,000 USD annual floor with choices made during setup. Preserve saved briefs.
- [ ] Add work mode (remote, hybrid, on-site) and acceptable work locations. Screening currently assumes remote from the country of residence. Work authorization records where someone may work and should remain a separate profile field.
- [ ] Support pay currency and hourly rates alongside monthly and annual pay. Use a user-selected schedule time zone. Pay comparison currently uses annual USD and schedules use São Paulo time.
- [ ] Make starter company boards an explicit opt-in. New workspaces currently start with five watched boards that they can remove.
- [ ] Generalize Jobgether’s regional discovery beyond the Brazil-to-South-America fallback. Use the chosen work locations when the provider has corresponding regional feeds.

### Show what the search accomplished

- [x] On Search runs, distinguish queued, collecting, screening, ready, partial, and failed. Make the next step clear. A completed search can find zero reviewable roles. For partial results, explain what was missed and point to any roles available to review. Offer **Run search** again after a failure.
- [x] Group source failures by category in run details. Recognize rate limits (HTTP 429), temporary unavailability (5xx, timeout, connection errors), blocked access (403), and missing sources (404/410) from recognizable HTTP errors and exception text. Use a generic summary for unknown failures. Keep the per-source technical details expandable and use worker logs for stack traces. If rate limits recur, investigate the worker's collection behavior.
- [x] Preserve the lightweight `/api/runs/latest` polling path. Give the inbox the latest discovery search's status so a newer link import or re-screening run cannot obscure it. Keep detailed receipts on Search runs.

### Guide users from setup to review

- [x] Start the empty inbox with a guided checklist. Fill the builder’s editable sections from the résumé, review and save search targets, and return to the inbox to run the first search. Persist completion and dismissal per workspace.

| Step | Completion |
| --- | --- |
| Confirm your search brief | The workspace has a saved brief with manually entered or AI-suggested target responsibilities. |
| Add profile evidence | The profile has saved facts available for matching. Users can import and confirm résumé facts or add evidence manually. |
| Complete a search | A real discovery run (`kind=search`) finishes successfully. A partial run counts when at least one source was checked successfully. A completed search can qualify even with zero roles. Demo runs, link imports, board refreshes, and re-screening do not qualify. |

- [x] Read the checklist state from the workspace's persisted data and expose only the fields the inbox needs. Refresh the state on return from Settings and update search progress through the existing polling flow. Check for qualifying searches independently of the latest run and the bounded run-history list.
- [x] When jobs are ready, guide users to open a role and review its evidence. When the inbox is empty, distinguish active screening, a completed search with zero reviewable roles, and results hidden by filters. Let users clear filters directly from the filtered empty state. Keep search failure and recovery visible even after onboarding ends.

**Acceptance checks**

- Settings links, tabs, schedule save and pause, and Sign out work in their intended modes. Verify that `?view=activity` still opens Search runs. Check keyboard navigation, active states, and the nav on mobile.
- Persist country and region selections, employment types, and posting language exclusions across a reload. Verify that only a workspace’s own choices affect screening and that unknown employer locations and employment types remain visible.
- Fresh and returning workspaces show accurate progress. Cover saving a reviewed brief, manual evidence, dismissal on reload, and checklist completion. A queued or failed search keeps the step open. Cover partial results and a successful search with zero roles.
- The runs view shows plain-language source failures with raw details available. Cover 429, 403, 404/410, 5xx, timeout, and an unknown error. Test that an import or re-screen leaves the first-search state intact and that job queues continue to refresh during active work without loading full run history.

## 2. Email digest for newly reviewable roles

Scope delivery around one opt-in daily digest under **Settings** for hosted accounts. Work through the worker and workspace data before choosing the email provider or delivery mechanism.

- [ ] Use the first time a role becomes reviewable in a workspace as the notification event. The run's `matches` count measures assessments, so a later re-screen can count the same role again. Use the canonical job identity and current review state when assembling the digest. Include only roles still available for review and skip empty digests.
- [ ] Store opt-in and delivery state per workspace. Resolve and verify the recipient from the WorkOS account through a server-side path the worker can use. Define the digest time zone and a durable delivery identity before shipping. Use that identity to make retries safe across worker restarts and provider timeouts.
- [ ] Show the verified destination and the opt-in control in Settings.

**Acceptance checks**

- Opt-in and opt-out persist and workspaces stay isolated. The first digest includes roles that become reviewable after opt-in. Subsequent digests exclude roles already sent or since removed from review.
- Worker retries, re-screening, and repeated collection of the same role avoid duplicate sends. Verify with a stubbed provider, including a failed send followed by retry.

## 3. Visual polish

- [ ] Improve loading states where users wait for a list or selected role. Use lightweight skeletons during loading, keep accessible status text, and distinguish loading from the prompt to select a role.
- [ ] Standardize functional icons and focus states where they help users scan and act. Keep the existing brand mark. Use short transitions where they clarify a state change and respect reduced-motion preferences.
- [ ] Add dark mode using semantic CSS variables. Follow the system preference by default and persist a manual override. Apply the preference before first paint and check text, status tags, and keyboard focus in both themes.

**Acceptance checks**

- Check inbox, role detail, and Settings at desktop and mobile widths. Verify contrast, keyboard focus, reduced motion, theme persistence, and initial rendering with a saved theme.

## Verification

Use the existing Playwright suite for user-facing behavior and backend tests for persisted status, search milestones, and delivery. Run the production build, which includes TypeScript checks, and follow the [repository test instructions](../README.md#develop-and-verify) for a disposable database and browser fixtures.
