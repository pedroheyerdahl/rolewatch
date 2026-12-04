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
};

/** @param {unknown[]} jobs */
export const browseResponse = (jobs, hasMore = false) => ({ jobs, has_more: hasMore });
export const emptyMetadata = { total: 0, facets: { title: [], place: [], status: [] } };

/** @param {boolean} watching */
export const runSummary = (watching) => ({
  watching,
  latest: {
    phase: 'ready',
    created_at: '2026-11-24T12:00:00Z',
    finished_at: null,
    source_failure_count: 0,
  },
});

/** @param {import('@playwright/test').Page | import('@playwright/test').BrowserContext} target
 * @param {() => unknown[]} jobs
 */
export const mockBrowse = (target, jobs) =>
  target.route('**/api/jobs/browse?*', (route) => route.fulfill({ json: browseResponse(jobs()) }));

/** @param {import('@playwright/test').Page | import('@playwright/test').BrowserContext} target
 * @param {() => unknown} summary
 */
export const mockLatestRun = (target, summary) =>
  target.route('**/api/runs/latest*', (route) => route.fulfill({ json: summary() }));
