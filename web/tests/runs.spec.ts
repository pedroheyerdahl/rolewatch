import { expect, test } from '@playwright/test';
import type { Run } from '../lib/types';
import {
  browseResponse,
  emptyMetadata,
  mockBrowse,
  mockLatestRun,
  pollingJob,
  runSummary,
} from './responses.mjs';

const searchRun = {
  id: 'search',
  kind: 'search',
  phase: 'ready' as Run['phase'],
  created_at: '2026-12-05T12:00:00Z',
  finished_at: null as Run['finished_at'],
  matches: 1,
  new_versions: 1,
  pending_assessments: 0,
  waiting_for_review: 0,
  source_checks: 1,
  source_failures: [],
};

test('Run search acknowledges the accepted request while history reloads', async ({ page }) => {
  await page.clock.install();
  const release = Promise.withResolvers<void>();
  const refreshing = Promise.withResolvers<void>();
  let accepted = false;
  const run = { ...searchRun, finished_at: '2026-12-05T12:00:10Z' };
  let history: (typeof run)[] = [];
  await page.route('**/api/runs', async (route) => {
    if (route.request().method() === 'POST') {
      accepted = true;
      history = [run];
      return route.fulfill({ status: 202, json: { ...run, phase: 'queued', finished_at: null } });
    }
    if (accepted) {
      refreshing.resolve();
      await release.promise;
    }
    await route.fulfill({ json: history });
  });
  await page.goto('/runs');
  await expect(page.getByText('No searches yet.')).toBeVisible();
  const search = page.getByRole('button', { name: 'Run search' });
  await search.click();
  await refreshing.promise;
  try {
    await expect(page.getByRole('status').getByText('Search queued')).toBeVisible();
    await expect(search).not.toHaveAttribute('aria-busy');
    await expect(search).toBeDisabled();
  } finally {
    release.resolve();
  }
  await expect(page.getByText('Search complete', { exact: true })).toBeVisible();
  await expect(search).toBeEnabled();

  const later = '2026-12-06T12:00:00Z';
  history = Array.from({ length: 50 }, (_, index) => ({
    ...run,
    id: `later-${index}`,
    kind: index ? 'rescreen' : 'search',
    phase: index ? 'ready' : 'partial',
    matches: 0,
    created_at: later,
    finished_at: later,
  }));
  await page.clock.fastForward(31_000);
  await expect(page.getByText('Completed with issues', { exact: true })).toBeVisible();
  await expect(page.getByText('Search queued', { exact: true })).toHaveCount(0);
  await expect(search).toBeEnabled();
});

test('Search runs polls only active work and refreshes history when an inbox update stops', async ({
  page,
}) => {
  await page.clock.install();
  let historyReads = 0;
  let activeReads = 0;
  const run = {
    ...searchRun,
    kind: 'rescreen',
    phase: 'collecting' as Run['phase'],
    inbox_revision: '0',
  };
  let countReads = 0;
  await page.route('**/api/jobs/metadata?scope=queues&*', (route) => {
    countReads++;
    return route.fulfill({
      json: { inbox_revision: run.inbox_revision, totals: { review: Number(run.inbox_revision) } },
    });
  });
  await page.route('**/api/runs', (route) => {
    historyReads++;
    return route.fulfill({ json: [run] });
  });
  await page.route('**/api/runs?active_only=true', (route) => {
    activeReads++;
    return route.fulfill({ json: ['error', 'ready'].includes(run.phase) ? [] : [run] });
  });
  await page.route(`**/api/runs/${run.id}/retry`, (route) => {
    run.phase = 'queued';
    return route.fulfill({ status: 202, json: { id: run.id } });
  });
  await page.goto('/runs');
  const inbox = page.getByRole('link', { name: /^Job inbox/ });
  const progress = page.getByRole('region', { name: 'Search progress' });
  await expect(progress.getByText('Preparing inbox update')).toBeVisible();
  await expect(progress.getByText('Inbox update', { exact: true })).toBeVisible();
  await expect(progress.getByText('Collection steps')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Run search' })).toBeEnabled();
  await page.clock.fastForward(4_000);
  await expect.poll(() => activeReads).toBe(1);
  expect(historyReads).toBe(1);
  expect(countReads).toBe(1);

  run.inbox_revision = '1';
  await page.clock.fastForward(4_000);
  await expect(inbox).toHaveAccessibleName('Job inbox 1');
  expect(countReads).toBe(2);
  run.phase = 'error';
  await page.clock.fastForward(4_000);
  await expect(progress.getByText('Inbox update failed')).toBeVisible();
  expect(historyReads).toBe(2);
  await progress.getByRole('button', { name: 'Retry inbox update' }).click();
  await expect(progress.getByText('Queued', { exact: true })).toBeVisible();

  run.phase = 'ready';
  await page.clock.fastForward(4_000);
  await expect(progress.getByText('Update complete')).toBeVisible();
});

test('inbox refreshes an older first page, then waits until deferred work can resume', async ({
  page,
}) => {
  await page.clock.install();
  let statusReads = 0;
  let browseReads = 0;
  let revision = '1';
  let polling = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await mockLatestRun(page, () => {
    statusReads++;
    const summary = runSummary(true, revision);
    return { ...summary, polling, latest: { ...summary.latest, phase: 'screening' } };
  });
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await page.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({
      json: ++browseReads === 1 ? browseResponse([]) : browseResponse([job], false, revision),
    }),
  );
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.goto('/inbox');
  await expect(page.getByRole('button', { name: /Data Engineer Example/ })).toBeVisible();
  expect(browseReads).toBe(2);
  const deferredStatusReads = statusReads;
  await page.clock.fastForward(16_000);
  expect(statusReads).toBe(deferredStatusReads);
  expect(browseReads).toBe(2);

  polling = true;
  revision = '2';
  await page.clock.fastForward(16_000);
  await expect.poll(() => browseReads).toBe(3);
  const resumedStatusReads = statusReads;
  await page.clock.fastForward(4_000);
  await expect.poll(() => statusReads).toBeGreaterThan(resumedStatusReads);
  expect(browseReads).toBe(3);
});

test('resuming an empty run shows completion before history reloads', async ({ page }) => {
  const release = Promise.withResolvers<void>();
  const run = { ...searchRun, phase: 'paused' as Run['phase'] };
  await page.route('**/api/runs', async (route) => {
    if (run.phase === 'ready') await release.promise;
    await route.fulfill({ json: [run] });
  });
  await page.route(`**/api/runs/${run.id}/screening`, (route) => {
    run.phase = 'ready';
    run.finished_at = '2026-12-05T12:00:10Z';
    return route.fulfill({ json: { paused: false, phase: 'ready' } });
  });

  await page.goto('/runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  try {
    await progress.getByRole('button', { name: 'Resume screening' }).click();
    await expect(progress.getByText('Search complete', { exact: true })).toBeVisible();
    await expect(progress.getByRole('button', { name: 'Cancel run' })).toHaveCount(0);
  } finally {
    release.resolve();
  }
});

test('cancelling a screening run updates Search runs and keeps Pause visually steady', async ({
  page,
}) => {
  const cancellation = Promise.withResolvers<void>();
  const run = {
    id: 'active-search',
    kind: 'search',
    phase: 'screening',
    blocks_search: true,
    created_at: '2026-11-26T12:00:00Z',
    finished_at: null as Run['finished_at'],
    matches: 0,
    waiting_for_review: 0,
    pending_assessments: 0,
    source_checks: 0,
    new_versions: 0,
    source_failures: [],
  };
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, (route) =>
    route.fulfill({ json: [run] }),
  );
  await page.route(`**/api/runs/${run.id}/cancel`, async (route) => {
    expect(route.request().method()).toBe('POST');
    await cancellation.promise;
    run.phase = 'cancelled';
    run.blocks_search = false;
    run.finished_at = '2026-11-26T12:00:15Z';
    return route.fulfill({ json: { cancelled: true } });
  });
  await page.goto('/runs');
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
    kind: 'search',
    phase: 'screening',
    created_at: '2026-12-02T23:38:00Z',
    finished_at: null,
    matches: 1,
    waiting_for_review: 0,
    pending_assessments: 10153,
    source_checks: 1,
    new_versions: 10421,
    source_failures: [],
    screening_budget_deferred: 10000,
    screening_budget_reasons: ['account_screening'],
    screening_daily_call_limit: 2500,
    screening_resumes_at: resumesAt as Run['screening_resumes_at'],
    blocks_search: true,
  };
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, (route) =>
    route.fulfill({ json: [run] }),
  );
  await page.route(`**/api/runs/${run.id}/screening`, (route) => {
    expect(route.request().method()).toBe('PUT');
    run.phase = route.request().postDataJSON().paused ? 'paused' : 'screening';
    run.blocks_search = run.phase === 'screening';
    return route.fulfill({ json: { paused: run.phase === 'paused', phase: run.phase } });
  });
  await page.goto('/runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  const notice = progress.getByText(/Rolewatch will retry automatically/);
  await expect(notice).toContainText('10000 jobs');
  await expect(
    progress.getByText('Your account can make 2,500 screening calls a day.', { exact: false }),
  ).toBeVisible();
  await expect(progress.getByText('Screening', { exact: true })).toBeVisible();
  await expect(notice.locator('time')).toHaveAttribute('datetime', resumesAt);
  await expect(progress.getByRole('progressbar')).toHaveAccessibleName('268 of 10421 processed');
  run.screening_budget_deferred = run.pending_assessments;
  await page.clock.fastForward(4_000);
  await expect(progress.getByText('Daily screening limit reached', { exact: true })).toBeVisible();
  await progress.getByRole('button', { name: 'Pause screening' }).click();
  await expect(progress.getByText('Screening paused', { exact: true })).toBeVisible();
  await expect(notice).toHaveCount(0);
  await expect(progress.getByRole('button', { name: 'Cancel run' })).toBeEnabled();
  await progress.getByRole('button', { name: 'Resume screening' }).click();
  await expect(notice).toBeVisible();
  run.screening_budget_reasons = ['shared_openai'];
  await page.clock.fastForward(30_000);
  await expect(progress.getByText('Shared OpenAI limit reached', { exact: true })).toBeVisible();
  await expect(
    progress.getByText('Your account can make 2,500 screening calls a day.', { exact: false }),
  ).toBeHidden();
  const search = page.getByRole('button', { name: 'Run search', exact: true });
  await expect(search).toBeDisabled();
  run.screening_budget_reasons = ['run_rechecks'];
  run.blocks_search = false;
  await page.clock.fastForward(30_000);
  await expect(progress.getByText('Daily recheck limit reached for this run')).toBeVisible();
  await expect(search).toBeEnabled();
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
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, (route) =>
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
          failed_assessments: 1, // Older API responses included this count.
          pending_assessments: 0,
          source_checks: 1,
          new_versions: 2,
          source_failures: [
            {
              name: 'Screening follow-up',
              category: 'openai_billing',
              stage: 'screening',
              error: null,
            },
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
            { name: 'Exa page verification', category: 'exa_billing', error: null },
            { name: 'Board', category: 'account_screening', error: null },
            { name: 'Screening follow-up', category: 'account_lifetime', error: null },
            ...[
              'model_refusal',
              'screening_confirmation_unavailable',
              'pay_confirmation_deferred',
              'pay_confirmation_unavailable',
              'eligibility_followup_deferred',
              'eligibility_followup_unavailable',
              'early_exclusion_unavailable',
              'employer_research_unavailable',
            ].map((category) => ({ name: 'Screening follow-up', category, error: null })),
            {
              name: 'G',
              category: 'failed',
              error: 'Unexpected response for a log entry about HTTP 429',
            },
          ],
        },
      ],
    }),
  );
  await page.goto('/runs');
  const featured = page.getByRole('region', { name: 'Search progress' }).filter({
    has: page.locator('summary time[datetime="2026-11-26T12:00:00Z"]'),
  });
  await expect(featured.getByText('Collecting openings', { exact: true })).toBeVisible();
  await expect(featured.getByText('Collection steps', { exact: true })).toBeVisible();
  const issues = featured.getByRole('list', { name: 'Source issues' });
  await expect(issues.getByText('Temporarily unavailable (2)', { exact: true })).toBeVisible();
  for (const label of [
    'The model could not assess an opening',
    'A mandatory screening check was unavailable',
    'Pay confirmation was deferred',
    'Pay confirmation was unavailable',
    'Eligibility follow-up was deferred',
    'Eligibility follow-up was unavailable',
    'The initial screening check was unavailable',
    'Employer research was unavailable',
  ]) {
    await expect(issues.getByText(`${label} (1)`, { exact: true })).toBeVisible();
  }

  phase = 'partial';
  await page.clock.fastForward(4_000);
  const partialLabel = featured.getByText('Search complete', { exact: true });
  const runSummaryRow = featured.locator('summary');
  const textColor = await runSummaryRow.evaluate((row) => getComputedStyle(row).color);
  await expect(partialLabel).toHaveCSS('color', textColor);
  const stateIcon = runSummaryRow.locator('.run-status-icon svg');
  await expect(stateIcon).toBeVisible();
  await expect(stateIcon).not.toHaveCSS('color', textColor);
  await expect(
    featured.getByText('Some job boards were busy. They will be rechecked on your next search.'),
  ).toBeVisible();
  await expect(page.getByRole('link', { name: 'Open job inbox' })).toHaveAttribute(
    'href',
    '/inbox',
  );
  for (const label of [
    'Blocked (1)',
    'No longer available (2)',
    'Rate limited (1)',
    'Temporarily unavailable (2)',
    'Failed (1)',
  ]) {
    await expect(issues.getByText(label, { exact: true })).toBeVisible();
  }
  await expect(featured).not.toContainText('Example Employer');
  await expect(featured).not.toContainText('Forbidden');
  await expect(featured.getByText("Jobs we couldn't check", { exact: true })).toHaveCount(0);
  await expect(featured.getByText(/Some pay or eligibility checks could not finish/)).toBeVisible();
  await expect(featured.getByText(/next board refresh after the daily limit resets/)).toBeVisible();
  await runSummaryRow.click();
  await expect(issues).toBeHidden();
  await expect(runSummaryRow.getByRole('status')).toHaveText(
    /OpenAI billing needs attention.*Exa billing needs attention.*Daily screening limit reached/,
  );
  await expect(runSummaryRow.getByText(/Lifetime provider budget reached/)).toBeVisible();
  await runSummaryRow.click();

  matches = 0;
  await page.clock.fastForward(30_000);
  await expect(featured).toContainText('0 newly screened matches · 0 need review');
  await expect(featured.getByText('Completed with issues', { exact: true })).toBeVisible();
  await expect(featured.getByText('Some sources or jobs could not be checked.')).toBeVisible();

  phase = 'ready';
  await page.clock.fastForward(30_000);
  await featured.getByRole('link', { name: 'Review search preferences' }).click();
  await expect(page).toHaveURL(/\/settings\/search-preferences$/);
});

test('a completed search expands to show reused assessments and new matches', async ({ page }) => {
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, (route) =>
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
  await page.goto('/runs');
  const run = page.getByRole('region', { name: 'Search progress' });
  const outcomes = run.getByText('0 newly screened matches · 0 need review · 2 assessments reused');
  const summary = run.locator('summary');
  await expect(summary).toContainText('Search complete');
  await expect(outcomes).toBeHidden();
  await summary.press('Enter');
  await expect(outcomes).toBeVisible();
  await summary.click();
  await expect(outcomes).toBeHidden();
});

test('the empty inbox starts a search and shows progress and incomplete results', async ({
  page,
}) => {
  await page.clock.install();
  let phase = 'ready';
  let searchRunning: boolean | undefined;
  let activeRun: string | null = null;
  let multipleCancelTargets = false;
  const cancellation = Promise.withResolvers<void>();
  await page.route('**/api/runs/latest*', (route) => {
    const summary = runSummary(activeRun !== null || multipleCancelTargets);
    return route.fulfill({
      json: {
        ...summary,
        active_run_id: activeRun,
        multiple_cancel_targets: multipleCancelTargets,
        latest_search: { ...summary.latest, phase },
        search_running: searchRunning,
        screening_billing_blocked: phase === 'paused',
      },
    });
  });
  await page.route('**/api/runs', (route) => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().postDataJSON()).toEqual({
      kind: 'search',
      timezone: expect.any(String),
    });
    phase = 'queued';
    searchRunning = true;
    activeRun = searchRun.id;
    return route.fulfill({ status: 202, json: { ...searchRun, phase } });
  });
  await page.route('**/api/runs/older-refresh/cancel', async (route) => {
    expect(route.request().method()).toBe('POST');
    await cancellation.promise;
    activeRun = null;
    return route.fulfill({ json: { cancelled: true } });
  });
  await mockBrowse(page, () => []);
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await page.goto('/inbox');
  const inbox = page.getByRole('region', { name: 'Job inbox' });
  await expect(inbox.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(page.getByRole('complementary', { name: 'Job details' })).toHaveCount(0);
  const activity = page.getByRole('status').filter({ hasText: 'Search in progress' });
  const runSearch = page.getByRole('button', { name: 'Run search', exact: true });
  await expect(runSearch).toHaveCount(1);
  await expect(inbox.getByRole('button')).toHaveCount(1);
  await inbox.getByRole('button', { name: 'Run search', exact: true }).click();
  await expect(activity).toBeVisible();
  await expect(runSearch).toBeDisabled();

  phase = 'screening';
  activeRun = 'older-search';
  searchRunning = false;
  await page.clock.fastForward(30_000);
  await expect(page.getByRole('status').filter({ hasText: 'Updates in progress' })).toBeVisible();
  await expect(runSearch).toBeEnabled();

  phase = 'ready';
  searchRunning = true;
  await page.clock.fastForward(4_000);
  await expect(activity).toBeVisible();
  await expect(runSearch).toBeDisabled();

  activeRun = null;
  multipleCancelTargets = true;
  await page.clock.fastForward(4_000);
  await expect(page.getByRole('button', { name: 'Cancel run' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Choose a run to cancel' })).toHaveAttribute(
    'href',
    '/runs',
  );

  phase = 'collecting';
  activeRun = 'active-search';
  multipleCancelTargets = false;
  await page.clock.fastForward(30_000);
  await expect(activity).toBeVisible();
  await expect(runSearch).toBeDisabled();
  await expect(page.getByRole('heading', { name: 'No jobs to review yet' })).toBeVisible();

  phase = 'partial';
  activeRun = 'older-refresh';
  searchRunning = false;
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
  const incomplete = page
    .getByRole('status')
    .filter({ hasText: 'Some sources or openings couldn’t be checked.' });
  await expect(incomplete.getByRole('link', { name: 'Search runs', exact: true })).toHaveAttribute(
    'href',
    '/runs',
  );
  await expect(inbox.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(inbox.getByRole('link')).toHaveCount(0);
  phase = 'paused';
  await page.clock.fastForward(30_000);
  const notice = page.getByRole('alert').filter({ hasText: 'OpenAI billing' });
  await expect(notice.getByRole('link', { name: 'Search runs' })).toHaveAttribute('href', '/runs');
});

test('Search runs picks up a scheduled search without closing the previous run', async ({
  page,
}) => {
  await page.clock.install();
  const previousSearch: Partial<Run> = {
    id: 'previous-search',
    kind: 'search',
    phase: 'ready',
    created_at: '2026-11-24T12:00:00Z',
    finished_at: '2026-11-24T12:00:10Z',
    matches: 2,
    waiting_for_review: 0,
    pending_assessments: 0,
    source_checks: 1,
    new_versions: 2,
    source_failures: [],
  };
  let runs: Partial<Run>[] = [];
  const { promise: historyReady, resolve: releaseHistory } = Promise.withResolvers<void>();
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, async (route) => {
    await historyReady;
    await route.fulfill({ json: runs });
  });
  await page.goto('/runs');
  try {
    await expect(page.getByRole('status')).toHaveText('Loading search runs…');
  } finally {
    releaseHistory();
  }
  await expect(page.getByText('No searches yet.')).toBeVisible();

  runs = [
    {
      ...previousSearch,
      id: 'live-update',
      kind: 'live',
      created_at: '2026-11-24T13:00:00Z',
      finished_at: '2026-11-24T13:00:10Z',
    },
    previousSearch,
    {
      ...previousSearch,
      id: 'missed-schedule',
      phase: 'cancelled',
      error: 'Scheduled time passed before collection started',
      created_at: '2026-11-24T11:00:00Z',
      finished_at: '2026-11-24T11:01:00Z',
      matches: 0,
      source_checks: 0,
      new_versions: 0,
    },
  ];
  await page.clock.fastForward(30_000);
  const row = page
    .getByRole('region', { name: 'Search progress' })
    .filter({ hasText: 'Search complete' });
  const summary = row.locator('summary');
  const collectionSteps = row.getByText('Collection steps', { exact: true });
  await summary.press('Enter');
  await expect(collectionSteps).toBeVisible();

  runs = [
    {
      ...previousSearch,
      id: 'scheduled',
      phase: 'queued',
      blocks_search: true,
      created_at: '2026-11-24T14:00:00Z',
      finished_at: null,
      matches: 0,
    },
    {
      ...previousSearch,
      id: 'billing-paused',
      kind: 'live',
      phase: 'paused',
      error: 'openai_billing',
      screening_billing_blocked: true,
      created_at: '2026-11-24T13:30:00Z',
      finished_at: null,
      pending_assessments: 2,
    },
    {
      ...previousSearch,
      id: 'active-background-update',
      kind: 'live',
      phase: 'screening',
      created_at: '2026-11-24T13:15:00Z',
      finished_at: null,
      pending_assessments: 1,
    },
    ...runs,
  ];
  await page.clock.fastForward(30_000);
  await expect(page.getByText('Queued', { exact: true })).toBeVisible();
  const sectionsAndRuns = page
    .locator('.runs-page')
    .getByRole('heading')
    .or(page.getByRole('region', { name: 'Search progress' }).locator('summary strong'));
  await expect(sectionsAndRuns).toHaveText([
    'Active',
    'Queued',
    'Screening blocked',
    'Screening',
    'Recent runs',
    'Update complete',
    'Search complete',
    'Cancelled',
  ]);
  await expect(page.getByText('Scheduled time passed before collection started')).toBeVisible();
  const blocked = page.getByRole('region', { name: 'Search progress' }).filter({
    hasText: 'Screening blocked',
  });
  await expect(blocked.getByText(/OpenAI billing needs attention/)).toBeVisible();
  await expect(blocked.getByText(/once OpenAI billing is restored/)).toBeVisible();
  await expect(blocked.getByRole('button', { name: 'Resume screening' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run search' })).toBeDisabled();
  await expect(collectionSteps).toBeVisible();
  await expect(summary).toBeFocused();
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
    ...runSummary(false, complete ? '1' : '0'),
    latest: complete
      ? { ...firstRun, created_at: '2026-11-24T13:00:00Z', finished_at: '2026-11-24T13:00:10Z' }
      : firstRun,
    latest_search: firstRun,
  }));
  await mockBrowse(
    page,
    () => (complete ? [job, newJob] : [job]),
    () => (complete ? '1' : '0'),
  );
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

  await page.goto('/inbox');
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
    ...runSummary(phase === 'collecting'),
    latest:
      phase === 'ready'
        ? runSummary(false).latest
        : { ...run, phase, finished_at: phase === 'error' ? run.finished_at : null },
  }));
  await mockBrowse(page, () => [pollingJob]);
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: pollingJob }));
  await page.route(/\/api\/runs(?:\?active_only=true)?$/, (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: [{ ...run, phase }] });
    expect(route.request().postDataJSON()).toEqual({
      kind: 'search',
      timezone: expect.any(String),
    });
    phase = 'collecting';
    return route.fulfill({ status: 202, json: { id: run.id } });
  });

  await page.goto('/inbox');
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  await page.getByRole('button', { name: 'Run search', exact: true }).click();
  await expect(page.getByText('Search in progress', { exact: true })).toBeVisible();
  phase = 'error';
  await page.clock.fastForward(4_000);
  const notice = page.getByRole('alert').filter({ hasText: 'Search failed' });
  await expect(notice.getByRole('link', { name: 'Search runs' })).toHaveAttribute('href', '/runs');
  await page.clock.fastForward(10_000);
  await expect(notice).toHaveCount(0);

  await page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('link', { name: 'Search runs' })
    .click();
  await expect(page.getByText('Search failed', { exact: true })).toBeVisible();
  const retry = page.getByRole('button', { name: 'Run search again', exact: true });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(page.getByText('Collecting openings', { exact: true })).toBeVisible();
});
