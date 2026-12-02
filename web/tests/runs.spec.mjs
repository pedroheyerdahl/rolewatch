import { expect, test } from '@playwright/test';

test('runs explain partial results and group source failures with expandable details', async ({ page }) => {
  await page.route('**/api/runs', route => route.fulfill({ json: [{
    id: 'partial-search', kind: 'search', phase: 'partial', created_at: '2026-11-26T12:00:00Z',
    matches: 1, waiting_for_review: 0, failed_assessments: 1, pending_assessments: 0, source_checks: 8, new_versions: 2,
    source_failures: [
      { name: 'A', category: 'rate_limited', error: 'HTTPError: HTTP Error 429: Too Many Requests' },
      { name: 'B', category: 'blocked', error: 'Forbidden' },
      { name: 'C', category: 'unavailable', error: 'Not Found' },
      { name: 'D', category: 'unavailable', error: 'Gone' },
      { name: 'E', category: 'temporarily_unavailable', error: 'Service Unavailable' },
      { name: 'F', category: 'temporarily_unavailable', error: 'Timed out' },
      { name: 'G', category: 'failed', error: 'Unexpected response for a log entry about HTTP 429' },
    ],
  }] }));
  await page.goto('/?view=runs');
  await expect(page.getByRole('link', { name: 'Open job inbox' })).toHaveAttribute('href', '/');
  await page.getByText('Run details', { exact: true }).click();
  for (const label of ['1 source rate-limited', '1 source blocked', '2 sources no longer available',
    '2 sources temporarily unavailable', '1 source failed']) {
    await expect(page.getByText(label, { exact: true })).toBeVisible();
  }
  const raw = page.getByText('HTTPError: HTTP Error 429: Too Many Requests', { exact: false });
  await expect(raw).toBeHidden();
  await page.getByText('Technical source details', { exact: true }).click();
  await expect(raw).toBeVisible();
});

test('Search runs picks up a scheduled search while the page is open', async ({ page }) => {
  await page.clock.install();
  let runs = [];
  let releaseHistory;
  const historyReady = new Promise(resolve => { releaseHistory = resolve; });
  await page.route('**/api/runs', async route => {
    await historyReady;
    await route.fulfill({ json: runs });
  });
  await page.route('**/api/schedule', route => route.fulfill({ json: { times: [] } }));
  await page.goto('/?view=activity');
  await expect(page.getByRole('heading', { name: 'Search runs' })).toBeVisible();
  await expect(page.getByText('No searches yet.')).toHaveCount(0);
  releaseHistory();
  await expect(page.getByText('No searches yet.')).toBeVisible();

  runs = [{ id: 'scheduled', kind: 'search', phase: 'queued', created_at: '2026-11-24T12:00:00Z', source_failures: [],
    matches: 0, waiting_for_review: 0, pending_assessments: 0, source_checks: 0, new_versions: 0 }];
  await page.clock.fastForward(30_000);
  await expect(page.getByText('Queued', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run search' })).toBeDisabled();
});

test('Search runs shows the outcome of each imported posting link', async ({ page }) => {
  const verified = 'https://jobs.lever.co/acme/imported';
  const unavailable = 'https://example.org/jobs/unavailable';
  await page.route('**/api/runs', route => route.fulfill({ json: [{
    id: 'import', kind: 'links', phase: 'partial', created_at: '2026-11-26T12:00:00Z', source_failures: [],
    matches: 0, waiting_for_review: 0, pending_assessments: 0, source_checks: 1, new_versions: 0,
    link_results: [
      { url: verified, state: 'verified', error: null },
      { url: unavailable, state: 'unverified', error: 'Fresh page content was unavailable.' },
    ],
  }] }));
  await page.route('**/api/schedule', route => route.fulfill({ json: { times: [] } }));
  await page.goto('/?view=runs');
  await page.getByText('Run details', { exact: true }).click();
  const links = page.getByRole('list', { name: 'Posting links' });
  await expect(links.getByRole('link', { name: verified })).toHaveAttribute('href', verified);
  await expect(links.getByText('Fresh page content was unavailable.')).toBeVisible();
});

test('failed searches are visibly distinct in the inbox and run history', async ({ page }) => {
  const run = { id: 'failed', kind: 'search', phase: 'error', created_at: '2026-11-26T12:00:00Z', source_failures: [],
    matches: 0, waiting_for_review: 0, pending_assessments: 0, source_checks: 0, new_versions: 0 };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: { watching: false, latest: run } }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: { jobs: [], total: 0 } }));
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: { totals: {}, facets: { title: [], place: [], status: [] } } }));
  await page.route('**/api/runs', route => route.fulfill({ json: [run] }));
  await page.goto('/');
  await expect(page.getByText('The latest search failed.', { exact: false })).toHaveClass(/\berror\b/);
  await page.goto('/?view=runs');
  const failed = page.getByText('This search could not finish.', { exact: false });
  await expect(failed).toHaveClass(/\berror\b/);
  await expect(failed.getByRole('link', { name: 'Run search again' })).toBeVisible();
  await expect(failed).not.toHaveAttribute('role', 'alert');
});
