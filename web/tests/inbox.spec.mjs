import { expect, test } from '@playwright/test';
import { browseResponse, pollingJob, runSummary } from './responses.mjs';

test('workspace navigation only loads data shown in the destination', async ({ page }) => {
  const requested = [];
  page.on('request', request => requested.push(new URL(request.url())));
  const load = (path) => page.waitForResponse(response => new URL(response.url()).pathname === path);

  const profile = load('/api/profile');
  await page.goto('/?view=profile');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  expect((await profile).ok()).toBe(true);
  const preferences = Promise.all([load('/api/criteria'), load('/api/companies')]);
  await page.getByRole('link', { name: 'Search preferences', exact: true }).click();
  expect((await preferences).every(response => response.ok())).toBe(true);
  expect(requested.some(url => url.pathname.startsWith('/api/runs'))).toBe(false);
  await page.goBack();
  await expect(page).toHaveURL(/view=profile/);
  await page.goForward();
  await expect(page).toHaveURL(/view=criteria/);
  await nav.getByRole('link', { name: 'Job inbox' }).click();
  const history = load('/api/runs');
  await page.getByRole('link', { name: 'Search runs', exact: true }).click();
  expect((await history).ok()).toBe(true);
  expect(requested.some(url => url.searchParams.has('_rsc'))).toBe(false);
});

test('returning to the inbox refreshes auto-opened job details', async ({ page }) => {
  let job = pollingJob;
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/jobs/browse?*', route => {
    const prefetch = new URL(route.request().url()).searchParams.has('include_first_detail');
    return route.fulfill({ json: { ...browseResponse([job]), first_detail: prefetch ? job : null } });
  });
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({ json: job }));

  await page.goto('/');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('heading', { name: job.title })).toBeVisible();
  await page.getByRole('link', { name: 'Search runs', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Recent runs' })).toBeVisible();

  job = { ...job, title: 'Updated job title' };
  await page.goBack();
  await expect(detail.getByRole('heading', { name: job.title })).toBeVisible();
});

test('reassessment completion refreshes the inbox during an earlier poll', async ({ page }) => {
  await page.clock.install();
  let state = 'review';
  let holdNextBrowse = false;
  const browseStarted = Promise.withResolvers();
  const releaseBrowse = Promise.withResolvers();
  const review = { ...pollingJob, review_pending: true, review_question: 'Confirm the fit?' };
  const match = { ...pollingJob, outcome: 'plausible', reason: 'Reassessment complete' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(state === 'queued') }));
  await page.route('**/api/jobs/browse?*', async route => {
    const json = browseResponse(state === 'review' ? [review] : state === 'complete' ? [match] : []);
    if (holdNextBrowse) {
      holdNextBrowse = false;
      browseStarted.resolve();
      await releaseBrowse.promise;
    }
    await route.fulfill({ json });
  });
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

  try {
    holdNextBrowse = true;
    const activeSummary = page.waitForResponse('**/api/runs/latest?*');
    await page.clock.fastForward(4000);
    await browseStarted.promise;
    await (await activeSummary).finished();

    state = 'complete';
    await page.clock.fastForward(4000);
    await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
    const detail = page.getByRole('complementary', { name: 'Job details' });
    await expect(detail.getByText('Reassessment complete', { exact: true })).toBeVisible();
  } finally {
    releaseBrowse.resolve();
  }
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
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await expect(status).toHaveValue('Submitted');
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toHaveCount(0);
});
