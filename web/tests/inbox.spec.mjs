import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: emptyMetadata }));
});

test('the inbox card and details show the screening verdicts', async ({ page }) => {
  const job = { ...pollingJob, outcome: 'strong', fit: {
    role: 'target', requirements: 'gaps', location: 'eligible', pay: 'unknown',
  } };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([job]) }));
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({ json: job }));

  await page.goto('/');
  const card = page.getByRole('button', { name: /Example.*Data Engineer/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(card).toHaveAttribute('aria-pressed', 'true');
  await expect(card.getByText('Selected', { exact: true })).toBeVisible();
  for (const panel of [card, detail]) {
    await expect(panel.getByText('Strong fit', { exact: true })).toBeVisible();
    await expect(panel.getByText('Role · Matches brief', { exact: true })).toBeVisible();
    await expect(panel.getByText('Requirements · Some gaps', { exact: true })).toBeVisible();
    await expect(panel.getByText('Location · Eligible', { exact: true })).toBeVisible();
    await expect(panel.getByText('Pay · Unconfirmed', { exact: true })).toBeVisible();
  }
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
  await page.getByRole('link', { name: /^Search runs:/ }).click();
  expect((await history).ok()).toBe(true);
  expect(requested.some(url => url.searchParams.has('_rsc'))).toBe(false);
});

test('returning to the inbox refreshes auto-opened job details', async ({ page }) => {
  let job = pollingJob;
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([job]) }));
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({ json: job }));

  await page.goto('/');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('heading', { name: job.title })).toBeVisible();
  await page.getByRole('link', { name: /^Search runs:/ }).click();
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
    json: state === 'review' ? review : state === 'complete' ? match : { ...pollingJob, outcome: state },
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

test('the first inbox page appears during polling while counts and detail are still loading', async ({ page }) => {
  await page.clock.install();
  const cards = Promise.withResolvers();
  const extras = Promise.withResolvers();
  let requests = 0;
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(true) }));
  await page.route('**/api/jobs/browse?*', async route => {
    requests++;
    await cards.promise;
    await route.fulfill({ json: browseResponse([pollingJob]) });
  });
  await page.route('**/api/jobs/metadata?*', async route => {
    await extras.promise;
    await route.fulfill({ json: { ...emptyMetadata, totals: { review: 1 } } });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, async route => {
    await extras.promise;
    await route.fulfill({ json: pollingJob });
  });

  try {
    await page.goto('/');
    await expect(page.getByText('Updates in progress', { exact: true })).toBeVisible();
    await expect.poll(() => requests).toBe(1);
    await page.clock.fastForward(4000);
    cards.resolve();
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
    expect(requests).toBe(1);
    const inbox = page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: /Job inbox/ });
    await expect(inbox).toHaveText('Job inbox');
    await expect(page.getByText('Loading job details…')).toBeVisible();

    extras.resolve();
    await expect(inbox).toContainText('1');
    await expect(page.getByRole('complementary', { name: 'Job details' }).getByRole('heading', { name: 'Data Engineer' })).toBeVisible();
  } finally {
    cards.resolve();
    extras.resolve();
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


test('filters and sort update the displayed job list', async ({ page }) => {
  const recent = { ...pollingJob, id: 'recent', title: 'Data Scientist' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => {
    const params = new URL(route.request().url()).searchParams;
    const jobs = params.get('pay') === 'published' ? [recent] : [pollingJob, recent];
    if (params.get('sort') === 'newest') jobs.reverse();
    return route.fulfill({ json: browseResponse(jobs) });
  });
  await page.route('**/api/jobs/recent', route => route.fulfill({ json: recent }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: pollingJob }));
  await page.goto('/');
  const list = page.getByRole('region', { name: 'Job inbox' });
  await expect(list.getByRole('button').first()).toContainText('Data Engineer');
  await page.getByLabel('Sort by').selectOption('newest');
  await expect(list.getByRole('button').first()).toContainText('Data Scientist');
  await page.getByText('Filters', { exact: true }).click();
  await page.getByLabel('Pay disclosure').selectOption('published');
  await expect(list.getByRole('button')).toHaveCount(1);
  await expect(list.getByRole('button').first()).toContainText('Data Scientist');
});

test('a failed search is included in the accessible run link', async ({ page }) => {
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: { ...runSummary(false), latest: { ...runSummary(false).latest, phase: 'error' } } }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([pollingJob]) }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: pollingJob }));
  await page.goto('/');
  await expect(page.getByRole('link', { name: /Search failed/ })).toBeVisible();
});

test('a stale keep decision reloads the job', async ({ page }) => {
  let changed = false;
  const review = { ...pollingJob, review_pending: true, review_question: 'Confirm the fit?' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([changed ? { ...review, review_pending: false } : review]) }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: changed ? { ...review, review_pending: false } : review }));
  await page.route(`**/api/jobs/${pollingJob.id}/review`, route => {
    changed = true;
    return route.fulfill({ status: 409, json: { detail: 'This version no longer needs a review. Refresh the job.' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Keep job' }).click();
  await expect(page.getByRole('button', { name: 'Keep job' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toContainText('Ready to review');
});
