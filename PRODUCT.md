# Rolewatch product vision

<!-- impeccable:product-schema 1 -->

This document describes what Rolewatch should do. See the [README](README.md)
for setup and the current workflow.

## Platform

web

## Users

People looking for work beyond their local job market who need to know which
openings they can realistically take.

## Product Purpose

Surface openings people would otherwise miss and give them enough context to
decide whether to apply without reading every job description from scratch.
Keep job discovery, decisions, and application history in one workspace that
can replace a separate spreadsheet or tracker.

## Capabilities and Constraints

**Find and verify open jobs.**

Find jobs that match the search brief on supported applicant tracking system
(ATS) boards and employers’ own careers sites. Use agentic web search to discover
employers and follow leads to individual openings. Preferred companies focus
part of the search while broad discovery continues. Verify who published each
opening and confirm that it is still active at the source. Recognize the same
role across sites and reposts. Let users search on demand or on a schedule and
see when a search is still running or has returned partial results.

**Build the search around the person.**

A résumé upload should fill in an editable profile with work history, skills,
education, certifications, and languages. The agent should suggest job titles
and responsibilities to search for and let the user steer those suggestions in
their own words.

Record where the user lives and where they’re authorized to work separately
from where they want employers to be based. Let users set preferences for pay,
work arrangement, employment type, and posting language, and choose companies
to watch or block.

Keep the professional Profile, Search preferences, and Schedule in Settings.
Use the Account menu for appearance and session actions.

Give visitors a clear example of what Rolewatch finds before they sign in.
Hosted signup is open to verified accounts with shared daily provider limits.
The operator can require invitations or cap total workspaces. After signing
in, guide new users through adding experience, confirming their search
preferences, and running their first search.

A private admin page shows workspace signup, activity, search outcomes,
applications, and provider usage. The admin can find, block, and unblock an
account with a recorded reason. Résumé and job content stay in the person's
workspace.

**Assess the work and explain the fit.**

Use the full profile and search preferences to explain what the job involves,
how it fits the user’s experience and goals, and whether they can do it from
where they live. Show whether remote means worldwide, within a region, or from
specific countries or cities.

Screen out an otherwise promising opening only when there’s evidence of a
conflict with a requirement. Keep undisclosed pay, unclear eligibility, and
other gaps visible under **Things to confirm**.

**Make each opening easy to act on.**

Use one inbox for openings that still need a decision. Make the actual work,
location, pay, and reasons for the match easy to scan on desktop and mobile.
**View job post** opens the original posting and asks whether the user applied.
Users can confirm an application there or use **Mark applied**. They can also
skip a role with an optional reason and restore skipped or screened-out roles.
When a saved decision is reversed, the inbox asks again after a new posting visit.
Carry those decisions across searches and reposts. Use them alongside feedback
to improve future matching.

**Track applications and outcomes.**

Let users update each application as it moves through the hiring process and
see where their active applications stand. Across the job search, show which
roles they skipped or applied to, which applications reached interviews or
offers, and at what stage rejections occurred.

## Inbox backlog

- **Loading and retry.** Review the inbox and job details on a slow connection.
  Check that useful content stays visible during refresh and that users can find
  the retry action after a failure. Consider a skeleton if loading causes a
  noticeable layout jump.
- **Application follow-up.** Help users find active applications that need
  attention and inspect an individual job's decision and status history.
  Stats & Trends already summarizes application stages and outcomes.
- **Daily new-match digest.** Revisit after the product stabilizes. The existing
  first-match email goes out once when a finished search leaves matches in the
  inbox. Let users opt in to a daily email in their workspace's time zone with
  newly verified matches and an inbox link. Honor opt-out, keep each workspace's
  matches private, skip days with no new matches, and prevent duplicate sends
  on retry.
