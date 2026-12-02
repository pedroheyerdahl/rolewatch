import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: emptyMetadata }));
});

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

test('keeping a job starts polling for its reassessment', async ({ page }) => {
  await page.clock.install();
  let state = 'review';
  let holdNextBrowse = false;
  const staleBrowse = Promise.withResolvers();
  const releaseStaleBrowse = Promise.withResolvers();
  const review = { ...pollingJob, review_pending: true, review_question: 'Confirm the fit?' };
  const match = { ...pollingJob, outcome: 'plausible', reason: 'Reassessment complete' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(state === 'queued') }));
  await page.route('**/api/jobs/browse?*', async route => {
    const json = browseResponse(state === 'review' ? [review] : state === 'complete' ? [match] : []);
    if (holdNextBrowse) {
      holdNextBrowse = false;
      staleBrowse.resolve();
      await releaseStaleBrowse.promise;
      return route.fulfill({ json }).catch(() => {});
    }
    return route.fulfill({ json });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({
    json: state === 'review' ? review : state === 'complete' ? match : { ...pollingJob, outcome: state },
  }));
  await page.route(`**/api/jobs/${pollingJob.id}/review`, route => {
    state = 'queued';
    return route.fulfill({ json: { queued: true } });
  });

  await page.goto('/');
  await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
  const keep = page.getByRole('button', { name: 'Keep job' });
  await expect(keep).toBeVisible();
  holdNextBrowse = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await staleBrowse.promise;
  await keep.click();
  await expect(page.getByRole('heading', { name: 'No jobs to review' })).toBeVisible();
  releaseStaleBrowse.resolve();
  await expect(page.getByText('Updates in progress', { exact: true })).toBeVisible();

  state = 'complete';
  await page.clock.fastForward(4000);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByText('Reassessment complete', { exact: true })).toBeVisible();
});

test('the inbox shows cards while counts and detail load and reuses its first request during polling', async ({ page }) => {
  await page.clock.install();
  let releaseCards, releaseExtras;
  const cardsReady = new Promise(resolve => { releaseCards = resolve; });
  const extrasReady = new Promise(resolve => { releaseExtras = resolve; });
  let browseRequests = 0;
  let metadataRequests = 0;
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(true) }));
  await page.route('**/api/jobs/browse?*', async route => {
    browseRequests++;
    await cardsReady;
    return route.fulfill({ json: browseResponse([pollingJob]) });
  });
  await page.route('**/api/jobs/metadata?*', async route => {
    metadataRequests++;
    await extrasReady;
    return route.fulfill({ json: {
      totals: { review: 1 },
      facets: { title: [], place: [], status: [{ value: 'Ready to review', count: 1 }] },
    } });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, async route => {
    await extrasReady;
    return route.fulfill({ json: pollingJob });
  });

  await page.goto('/');
  await expect(page.getByText('Updates in progress', { exact: true })).toBeVisible();
  await expect.poll(() => browseRequests).toBe(1);
  await page.clock.runFor(4000);
  expect(browseRequests).toBe(1);

  releaseCards();
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('heading', { name: 'Data Engineer' })).toHaveCount(0);
  const inbox = page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: /Job inbox/ });
  await expect(inbox).toHaveText('Job inbox');
  await page.getByLabel('Status', { exact: true }).click();
  await expect(page.getByText('Loading options…', { exact: true }).filter({ visible: true })).toBeVisible();
  expect(browseRequests).toBe(1);
  await page.clock.runFor(4000);
  await expect.poll(() => browseRequests).toBe(2);
  expect(metadataRequests).toBe(1);

  releaseExtras();
  await expect(detail.getByRole('heading', { name: 'Data Engineer' })).toBeVisible();
  await expect(inbox).toContainText('1');
  await expect(page.getByRole('checkbox', { name: /Ready to review/ })).toBeVisible();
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
