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

/** @param {boolean} watching */
export const runSummary = (watching, inboxRevision = '0') => ({
  watching,
  polling: watching,
  inbox_revision: inboxRevision,
  search_running: false,
  latest_search: {
    phase: 'ready',
    created_at: '2026-11-24T12:00:00Z',
    finished_at: null,
    source_failure_count: 0,
  },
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
 * @param {() => unknown} summary
 */
export const mockLatestRun = (target, summary) =>
  target.route('**/api/runs/latest*', (route) => route.fulfill({ json: summary() }));
