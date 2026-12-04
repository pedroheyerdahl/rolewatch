import { expect, test } from '@playwright/test';
import type { Run } from '../lib/types';
import { emptyMetadata, mockBrowse, mockLatestRun, pollingJob, runSummary } from './responses.mjs';

test('cancelling a screening run updates Search runs and keeps Pause visually steady', async ({
  page,
}) => {
  const cancellation = Promise.withResolvers<void>();
  const run = {
    id: 'active-search',
    kind: 'search',
    phase: 'screening',
    created_at: '2026-11-26T12:00:00Z',
    finished_at: null as Run['finished_at'],
    matches: 0,
    waiting_for_review: 0,
    failed_assessments: 0,
    pending_assessments: 0,
    source_checks: 0,
    new_versions: 0,
    source_failures: [],
  };
  await page.route('**/api/runs', (route) => route.fulfill({ json: [run] }));
  await page.route(`**/api/runs/${run.id}/cancel`, async (route) => {
    expect(route.request().method()).toBe('POST');
    await cancellation.promise;
    run.phase = 'cancelled';
    run.finished_at = '2026-11-26T12:00:15Z';
    return route.fulfill({ json: { cancelled: true } });
  });
  await page.goto('/app?view=runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  const cancel = progress.getByRole('button', { name: 'Cancel run' });
  const pause = progress.getByRole('button', { name: 'Pause screening' });
  await cancel.click();
  try {
    await expect(cancel).toHaveCSS('opacity', '0.55');
    await expect(pause).toBeDisabled();
    await expect(pause).toHaveCSS('opacity', '1');
    await expect(page.getByRole('button', { name: 'Run search' })).toHaveCSS('opacity', '0.55');
  } finally {
    cancellation.resolve();
  }
  await expect(progress.getByText(/^Cancelled/)).toBeVisible();
  await expect(progress.getByRole('button', { name: 'Cancel run' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Run search' })).toBeEnabled();
});

test('screening shows the budget reset in local time and can be paused and resumed', async ({
  page,
}) => {
  await page.clock.install();
  const resumesAt = '2026-12-04T00:00:00Z';
  const run = {
    id: 'recheck',
    kind: 'live',
    phase: 'screening',
    created_at: '2026-12-02T23:38:00Z',
    finished_at: null,
    matches: 1,
    waiting_for_review: 0,
    failed_assessments: 0,
    pending_assessments: 10153,
    source_checks: 1,
    new_versions: 10421,
    source_failures: [],
    screening_budget_deferred: 10000,
    screening_resumes_at: resumesAt as Run['screening_resumes_at'],
  };
  await page.route('**/api/runs', (route) => route.fulfill({ json: [run] }));
  await page.route(`**/api/runs/${run.id}/screening`, (route) => {
    expect(route.request().method()).toBe('PUT');
    run.phase = route.request().postDataJSON().paused ? 'paused' : 'screening';
    return route.fulfill({ json: { paused: run.phase === 'paused' } });
  });
  await page.goto('/app?view=runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  const notice = progress.getByText(/Daily screening limit reached/);
  await expect(notice).toContainText('10000 jobs');
  await expect(progress.getByRole('heading', { name: 'Screening', exact: true })).toBeVisible();
  await expect(notice.locator('time')).toHaveAttribute('datetime', resumesAt);
  await expect(progress.getByRole('progressbar')).toHaveAccessibleName('268 of 10421 processed');
  run.screening_budget_deferred = run.pending_assessments;
  await page.clock.fastForward(4_000);
  await expect(progress.getByRole('heading', { name: 'Waiting to screen' })).toBeVisible();
  await progress.getByRole('button', { name: 'Pause screening' }).click();
  await expect(progress.getByRole('heading', { name: 'Screening paused' })).toBeVisible();
  await expect(notice).toHaveCount(0);
  await expect(progress.getByRole('button', { name: 'Cancel run' })).toBeEnabled();
  await progress.getByRole('button', { name: 'Resume screening' }).click();
  await expect(notice).toBeVisible();
  run.screening_budget_deferred = 0;
  run.screening_resumes_at = null;
  await page.clock.fastForward(30_000);
  await expect(notice).toHaveCount(0);
});

test('runs explain partial results and report failed checks without employer details', async ({
  page,
}) => {
  await page.clock.install();
  let phase = 'collecting';
  let matches = 1;
  await page.route('**/api/runs', (route) =>
    route.fulfill({
      json: [
        {
          id: 'live-update',
          kind: 'live',
          phase: 'ready',
          created_at: '2026-11-26T13:00:00Z',
          matches: 0,
          waiting_for_review: 0,
          pending_assessments: 0,
          new_versions: 0,
          source_failures: [],
        },
        {
          id: 'partial-search',
          kind: 'search',
          phase,
          created_at: '2026-11-26T12:00:00Z',
          matches,
          waiting_for_review: 0,
          failed_assessments: 1,
          pending_assessments: 0,
          source_checks: 1,
          new_versions: 2,
          source_failures: [
            {
              name: 'A',
              category: 'rate_limited',
              error: 'HTTPError: HTTP Error 429: Too Many Requests',
            },
            { name: 'Example Employer', category: 'blocked', error: 'Forbidden' },
            { name: 'C', category: 'unavailable', error: 'Not Found' },
            { name: 'D', category: 'unavailable', error: 'Gone' },
            { name: 'E', category: 'temporarily_unavailable', error: 'Service Unavailable' },
            { name: 'F', category: 'temporarily_unavailable', error: 'Timed out' },
            {
              name: 'G',
              category: 'failed',
              error: 'Unexpected response for a log entry about HTTP 429',
            },
          ],
        },
        {
          id: 'earlier-search',
          kind: 'search',
          phase: 'ready',
          created_at: '2026-11-25T12:00:00Z',
          matches: 0,
          waiting_for_review: 0,
          pending_assessments: 1,
          new_versions: 0,
          source_failures: [],
        },
      ],
    }),
  );
  await page.goto('/app?view=runs');
  const featured = page.getByRole('region', { name: 'Search progress' }).first();
  await expect(featured.getByRole('heading', { name: 'Collecting openings' })).toBeVisible();
  await expect(
    featured.getByText('1 job awaiting screening from earlier runs', { exact: true }),
  ).toBeVisible();
  await featured.getByText('Run details', { exact: true }).click();
  await expect(featured.getByText('Collection steps', { exact: true })).toBeVisible();
  const issues = featured.getByRole('list', { name: 'Source issues' });
  await expect(issues.getByText('Temporarily unavailable (2)', { exact: true })).toBeVisible();

  phase = 'partial';
  await page.clock.fastForward(4_000);
  await expect(page.getByText('Completed with issues', { exact: true })).toBeVisible();
  await expect(
    page.getByText('Some sources or jobs could not be checked.', { exact: false }),
  ).toBeVisible();
  await expect(page.getByRole('link', { name: 'Open job inbox' })).toHaveAttribute('href', '/app');
  for (const label of [
    'Blocked (1)',
    'No longer available (2)',
    'Temporarily unavailable (3)',
    'Failed (1)',
  ]) {
    await expect(issues.getByText(label, { exact: true })).toBeVisible();
  }
  await expect(featured).not.toContainText('Example Employer');
  await expect(featured).not.toContainText('Forbidden');

  matches = 0;
  await page.clock.fastForward(30_000);
  await expect(featured).toContainText('0 newly screened matches · 0 need review');
  await expect(featured.getByRole('heading', { name: 'Completed with issues' })).toBeVisible();

  phase = 'ready';
  await page.clock.fastForward(30_000);
  await featured.getByRole('link', { name: 'Review search preferences' }).click();
  await expect(page).toHaveURL(/\/app\?view=criteria$/);
});

test('a repeat search shows reused assessments alongside newly screened matches', async ({
  page,
}) => {
  await page.route('**/api/runs', (route) =>
    route.fulfill({
      json: [
        {
          id: 'repeat-search',
          kind: 'search',
          phase: 'ready',
          created_at: '2026-11-26T12:00:00Z',
          finished_at: '2026-11-26T12:00:10Z',
          matches: 0,
          waiting_for_review: 0,
          pending_assessments: 0,
          source_checks: 1,
          new_versions: 0,
          source_failures: [],
          postings: { reused: 2 },
        },
      ],
    }),
  );
  await page.goto('/app?view=runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  await expect(progress.getByRole('heading', { name: 'Search complete' })).toBeVisible();
  await expect(
    progress.getByText('0 newly screened matches · 0 need review · 2 assessments reused'),
  ).toBeVisible();
});

test('the inbox shows live search activity and leaves incomplete results in Search runs', async ({
  page,
}) => {
  await page.clock.install();
  let phase = 'ready';
  let activeRun: string | null = null;
  const initialStatus = Promise.withResolvers<void>();
  const cancellation = Promise.withResolvers<void>();
  await page.route('**/api/runs/latest*', async (route) => {
    await initialStatus.promise;
    const summary = runSummary(activeRun !== null);
    return route.fulfill({
      json: { ...summary, active_run_id: activeRun, latest_search: { ...summary.latest, phase } },
    });
  });
  await page.route('**/api/runs/older-refresh/cancel', async (route) => {
    expect(route.request().method()).toBe('POST');
    await cancellation.promise;
    activeRun = null;
    return route.fulfill({ json: { cancelled: true } });
  });
  await mockBrowse(page, () => []);
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  try {
    await page.goto('/app');
    await expect(
      page.getByRole('heading', { name: 'No jobs to review', exact: true }),
    ).toBeVisible();
  } finally {
    initialStatus.resolve();
  }
  await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(page.getByRole('complementary', { name: 'Job details' })).toHaveCount(0);
  const activity = page.getByRole('status').filter({ hasText: 'Search in progress' });
  const runSearch = page.getByRole('button', { name: 'Run search', exact: true });
  await expect(activity).toHaveCount(0);

  phase = 'collecting';
  activeRun = 'active-search';
  await page.clock.fastForward(30_000);
  await expect(activity).toBeVisible();
  await expect(runSearch).toBeDisabled();
  await expect(page.getByRole('heading', { name: 'No jobs to review yet' })).toBeVisible();

  phase = 'partial';
  activeRun = 'older-refresh';
  await page.clock.fastForward(4_000);
  await expect(activity).toHaveCount(0);
  await expect(page.getByRole('status').filter({ hasText: 'Updates in progress' })).toBeVisible();
  const cancel = page.getByRole('button', { name: 'Cancel run' });
  await cancel.click();
  try {
    await expect(cancel).toHaveCSS('opacity', '0.55');
    await expect(runSearch).toBeDisabled();
    await expect(runSearch).toHaveCSS('opacity', '1');
  } finally {
    cancellation.resolve();
  }
  await expect(cancel).toHaveCount(0);
  await expect(runSearch).toBeEnabled();
  await expect(
    page.getByText(/partial results|latest search was incomplete|completed with issues/i),
  ).toHaveCount(0);
});

test('Search runs picks up a scheduled search while the page is open', async ({ page }) => {
  await page.clock.install();
  let runs: Partial<Run>[] = [];
  const { promise: historyReady, resolve: releaseHistory } = Promise.withResolvers<void>();
  await page.route('**/api/runs', async (route) => {
    await historyReady;
    await route.fulfill({ json: runs });
  });
  await page.route('**/api/schedule', (route) =>
    route.fulfill({ json: { mode: 'daily', times: [], timezone: null } }),
  );
  await page.goto('/app?view=runs');
  await expect(page.getByRole('heading', { name: 'Search runs' })).toBeVisible();
  await expect(page.getByText('No searches yet.')).toHaveCount(0);
  releaseHistory();
  await expect(page.getByText('No searches yet.')).toBeVisible();

  runs = [
    {
      id: 'scheduled',
      kind: 'search',
      phase: 'queued',
      created_at: '2026-11-24T12:00:00Z',
      source_failures: [],
      matches: 0,
      waiting_for_review: 0,
      pending_assessments: 0,
      source_checks: 0,
      new_versions: 0,
    },
  ];
  await page.clock.fastForward(30_000);
  await expect(page.getByText('Queued', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run search' })).toBeDisabled();
});

test('a run that finishes between idle polls refreshes the inbox, counts, and open job', async ({
  page,
}) => {
  await page.clock.install();
  const job = { ...pollingJob, outcome: 'plausible' };
  const newJob = { ...job, id: 'new-posting', title: 'Analytics Engineer' };
  const firstRun = { ...runSummary(false).latest, finished_at: '2026-11-24T12:00:15Z' };
  let complete = false;
  await mockLatestRun(page, () => ({
    watching: false,
    latest: complete
      ? { ...firstRun, created_at: '2026-11-24T13:00:00Z', finished_at: '2026-11-24T13:00:10Z' }
      : firstRun,
    latest_search: firstRun,
  }));
  await mockBrowse(page, () => (complete ? [job, newJob] : [job]));
  await page.route('**/api/jobs/metadata?*', (route) => {
    const total = complete ? 2 : 1;
    return route.fulfill({ json: { ...emptyMetadata, total, totals: { review: total } } });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill({
      json: {
        ...job,
        reason: complete ? 'Assessment updated' : 'Original assessment',
      },
    }),
  );

  await page.goto('/app');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByText('Original assessment', { exact: true })).toBeVisible();
  const inbox = page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('link', { name: /Job inbox/ });
  await expect(inbox).toContainText('1');

  complete = true;
  await page.clock.fastForward(30_000);
  await expect(page.getByRole('button', { name: /Analytics Engineer/ })).toBeVisible();
  await expect(inbox).toContainText('2');
  await expect(detail.getByText('Assessment updated', { exact: true })).toBeVisible();
});

test('a failed search shows a temporary link to its history even with jobs in the inbox', async ({
  page,
}) => {
  await page.clock.install();
  const run = {
    id: 'failed',
    kind: 'search',
    phase: 'error',
    created_at: '2026-11-26T12:00:00Z',
    source_failures: [],
    finished_at: '2026-11-26T12:00:10Z',
    matches: 0,
    waiting_for_review: 0,
    pending_assessments: 0,
    source_checks: 0,
    new_versions: 0,
  };
  let phase = 'ready';
  await mockLatestRun(page, () => ({
    watching: phase === 'collecting',
    latest:
      phase === 'ready'
        ? runSummary(false).latest
        : { ...run, phase, finished_at: phase === 'error' ? run.finished_at : null },
  }));
  await mockBrowse(page, () => [pollingJob]);
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: pollingJob }));
  await page.route('**/api/runs', (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: [{ ...run, phase }] });
    expect(route.request().postDataJSON()).toEqual({ kind: 'search' });
    phase = 'collecting';
    return route.fulfill({ status: 202, json: { id: run.id } });
  });

  await page.goto('/app');
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  await page.getByRole('button', { name: 'Run search', exact: true }).click();
  await expect(page.getByText('Search in progress', { exact: true })).toBeVisible();
  phase = 'error';
  await page.clock.fastForward(4_000);
  const notice = page.getByRole('alert').filter({ hasText: 'Search failed' });
  await expect(notice.getByRole('link', { name: 'Search runs' })).toHaveAttribute(
    'href',
    '/app?view=runs',
  );
  await page.clock.fastForward(10_000);
  await expect(notice).toHaveCount(0);

  await page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('link', { name: 'Search runs' })
    .click();
  await expect(page.getByRole('heading', { name: 'Search failed' })).toBeVisible();
  const retry = page.getByRole('button', { name: 'Run search again', exact: true });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(page.getByRole('heading', { name: 'Collecting openings' })).toBeVisible();
});
