// @ts-check

/** A job as the API sends it, so a changed response shape fails the type check here.
 * @type {import('../lib/types').JobDetail} */
export const pollingJob = {
  id: 'polling-fixture',
  version: 'a'.repeat(64),
  title: 'Data Engineer',
  company: 'Example',
  work_location: { arrangement: 'remote', places: ['Brazil'], posted: false },
  salary: null,
  pay: null,
  status: 'Not applied yet',
  next_action: null,
  closed_at_stage: null,
  posting_status: null,
  outcome: 'unassessed',
  fit: null,
  screening_criterion: null,
  avoided_duty: null,
  reason: '',
  review_pending: false,
  screened_out: false,
  restored: false,
  previous_assessment: false,
  screening_stage: null,
  status_changed_at: null,
  posted_at: null,
  found_at: null,
  skip_reason: null,
  application_event_id: null,
  posting_clicked_at: null,
  application_prompt_dismissed: false,
  posting_url: null,
  alternate_postings: [],
  description: null,
  hq_evidence: null,
  hq_source: null,
  location_source: null,
  has_live_source: true,
  may_be_closed: false,
  posting_closed_at: null,
  has_current_assessment: true,
  evidence: [],
  profile_facts: [],
  uncertainties: [],
  unknowns: [],
  review_question: null,
  profile_question: null,
  role_level: null,
  restored_screening: null,
};

/** @param {unknown[]} jobs */
export const browseResponse = (jobs, hasMore = false, inboxRevision = '0') => ({
  jobs,
  has_more: hasMore,
  inbox_revision: inboxRevision,
});
/** @param {Partial<import('../lib/types').JobMetadata['facets']>} [facets] */
export const filteredMetadata = (total = 0, facets = {}) => ({
  total,
  facets: { title: [], place: [], status: [], ...facets },
});

/** @param {Partial<import('../lib/types').JobCounts>} [totals] */
export const queueMetadata = (totals = {}) => ({
  totals: { review: 0, applications: 0, skipped: 0, screened_out: 0, ...totals },
});

/** @param {import('@playwright/test').Page | import('@playwright/test').BrowserContext} target
 * @param {(params: URLSearchParams) => unknown} [response]
 */
export const mockMetadata = (
  target,
  response = (params) => (params.get('scope') === 'queues' ? queueMetadata() : filteredMetadata()),
) =>
  target.route(
    ({ pathname, searchParams }) =>
      pathname === '/api/jobs/metadata' &&
      ['queues', 'filtered'].includes(searchParams.get('scope') ?? ''),
    async (route) =>
      route.fulfill({ json: await response(new URL(route.request().url()).searchParams) }),
  );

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
export const mockMatching = (target, status = () => matchingStatus(false)) =>
  target.route('**/api/matching', (route) => route.fulfill({ json: status() }));
