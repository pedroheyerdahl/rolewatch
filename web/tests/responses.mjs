// @ts-check

export const pollingJob = {
  id: 'polling-fixture',
  version: 'a'.repeat(64),
  title: 'Data Engineer',
  company: 'Example',
  status: 'Not applied yet',
  fit: null,
  evidence: [],
  profile_facts: [],
  uncertainties: [],
  unknowns: [],
};

/** @param {unknown[]} jobs */
export const browseResponse = (jobs, hasMore = false, inboxRevision = '0') => ({
  jobs,
  has_more: hasMore,
  inbox_revision: inboxRevision,
});
export const emptyMetadata = { total: 0, facets: { title: [], place: [], status: [] } };

/** The inbox's matching status, busy while a pass checks jobs.
 * @param {boolean} busy
 */
export const matchingStatus = (busy, inboxRevision = '0') => ({
  matching: busy,
  onboarding: { brief_saved: true, has_evidence: true, search_completed: true, hidden: true },
  index: null,
  checking: { count: busy ? 1 : 0, delay: null, resumes_at: null },
  latest_pass: {
    started_at: '2026-11-24T12:00:00Z',
    finished_at: busy ? null : '2026-11-24T12:05:00Z',
    total: 1,
    checked: busy ? 0 : 1,
    matches: busy ? 0 : 1,
  },
  updated_at: busy ? null : '2026-11-24T12:05:00Z',
  new_since_visit: 0,
  inbox_revision: inboxRevision,
});

/** @param {import('@playwright/test').Page | import('@playwright/test').BrowserContext} target
 * @param {() => unknown[]} jobs
 * @param {() => string} [revision]
 */
export const mockBrowse = (target, jobs, revision = () => '0') =>
  target.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse(jobs(), false, revision()) }),
  );

/** @param {import('@playwright/test').Page | import('@playwright/test').BrowserContext} target
 * @param {() => unknown} status
 */
export const mockMatching = (target, status) =>
  target.route('**/api/matching', (route) => route.fulfill({ json: status() }));
