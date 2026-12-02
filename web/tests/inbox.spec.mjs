import { expect, test } from '@playwright/test';
import { browseResponse, pollingJob, runSummary } from './responses.mjs';

test('workspace navigation only loads data shown in the destination', async ({ page }) => {
  const requested = [];
  page.on('request', request => requested.push(new URL(request.url())));
  const load = (path) => page.waitForResponse(response => new URL(response.url()).pathname === path);

  const summary = load('/api/runs/latest');
  await page.goto('/');
  await summary;
  expect(requested.some(url => url.pathname === '/api/runs')).toBe(false);
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  requested.length = 0;
  const profile = load('/api/profile');
  await nav.getByRole('link', { name: 'Settings', exact: true }).click();
  expect((await profile).ok()).toBe(true);
  const preferences = Promise.all([load('/api/criteria'), load('/api/companies')]);
  await page.getByRole('link', { name: 'Search preferences', exact: true }).click();
  expect((await preferences).every(response => response.ok())).toBe(true);
  expect(requested.some(url => url.pathname.startsWith('/api/runs'))).toBe(false);
  await page.goBack();
  await expect(page).toHaveURL(/view=profile/);
  await page.goForward();
  await expect(page).toHaveURL(/view=criteria/);
  const returnSummary = load('/api/runs/latest');
  await nav.getByRole('link', { name: 'Job inbox' }).click();
  await returnSummary;
  await expect(page.getByRole('link', { name: 'Ranking history' })).toHaveCount(0);
  await expect(nav.getByRole('group', { name: 'Insights' })).toHaveCount(0);

  const history = load('/api/runs');
  await page.getByRole('link', { name: 'Search runs', exact: true }).click();
  expect((await history).ok()).toBe(true);
  expect(requested.some(url => url.searchParams.has('_rsc'))).toBe(false);
});

test('keeping a job starts polling for its reassessment', async ({ page }) => {
  await page.clock.install();
  let state = 'review';
  const review = { ...pollingJob, review_pending: true, review_question: 'Confirm the fit?' };
  const match = { ...pollingJob, outcome: 'plausible', reason: 'Reassessment complete' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(state === 'queued') }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({
    json: browseResponse(state === 'review' ? [review] : state === 'complete' ? [match] : []),
  }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({
    json: state === 'complete' ? match : { ...pollingJob, outcome: state },
  }));
  await page.route(`**/api/jobs/${pollingJob.id}/review`, route => {
    state = 'queued';
    return route.fulfill({ json: { queued: true } });
  });

  await page.goto('/');
  await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Keep job' }).click();
  await expect(page.getByRole('heading', { name: 'No jobs to review' })).toBeVisible();
  await expect(page.getByText('Updates in progress', { exact: true })).toBeVisible();

  state = 'complete';
  await page.clock.fastForward(4000);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByText('Reassessment complete', { exact: true })).toBeVisible();
});

test('Screened out receives new results during an active search', async ({ page }) => {
  await page.clock.install();
  let watching = false;
  let screened = false;
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(watching) }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({
    json: browseResponse(screened ? [{ ...pollingJob, screened_out: true, outcome: 'excluded' }] : []),
  }));

  await page.goto('/');
  await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
  watching = true;
  const summary = page.waitForResponse('**/api/runs/latest', { timeout: 5000 });
  await page.getByRole('link', { name: 'Screened out' }).click();
  await expect(page.getByRole('heading', { name: 'No screened-out jobs' })).toBeVisible();
  await (await summary).finished();
  screened = true;
  await page.clock.runFor(4000);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
});

test('focusing the inbox refreshes an application changed elsewhere', async ({ page }) => {
  let submitted = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse(submitted ? [] : [job]) }));
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({
    json: { ...job, status: submitted ? 'Submitted' : job.status },
  }));
  await page.goto('/');
  const status = page.getByRole('combobox', { name: 'Job status' });
  await expect(status).toHaveValue('Not applied yet');
  submitted = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(status).toHaveValue('Submitted');
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toHaveCount(0);
});
