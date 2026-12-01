import { expect, test } from '@playwright/test';

const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';

test('applications, skip and restore decisions, feedback, and undo', async ({ page }) => {
  const requested = [];
  // Keep every request in the demo workspace while exercising the real API and worker.
  await page.context().route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    requested.push(url);
    if (url.pathname === '/api/runs' && request.method() === 'POST') {
      await route.continue({ postData: JSON.stringify({ kind: 'demo' }) });
    } else if (url.pathname.startsWith('/api/runs') || url.pathname.startsWith('/api/jobs/') || url.pathname === '/api/screening-feedback') {
      url.searchParams.set('workspace', 'demo');
      await route.continue({ url: url.href });
    } else {
      await route.continue();
    }
  });

  await page.goto(origin);
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const skipDialog = page.getByRole('dialog', { name: 'Skip this role?' });
  const restoreDialog = page.getByRole('dialog', { name: 'Restore this role?' });
  await expect(nav.getByRole('link', { name: 'Job inbox' })).toHaveAttribute('aria-current', 'page');
  await page.getByRole('button', { name: 'Run search' }).click();

  // Preserve the existing application path and the refresh of an externally changed status.
  const atlas = page.getByRole('button', { name: /Atlas Data.*Staff Data Platform Engineer/ });
  await expect(atlas).toBeVisible();
  const firstPageResponse = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/jobs/browse' && url.searchParams.has('include_first_detail');
  });
  requested.length = 0;
  await page.reload();
  const firstPage = await (await firstPageResponse).json();
  expect(firstPage.first_detail?.id).toBe(firstPage.jobs[0].id);
  await expect(detail.getByRole('heading', { name: firstPage.first_detail.title })).toBeVisible();
  expect(requested.some(url => url.pathname === `/api/jobs/${firstPage.first_detail.id}`)).toBe(false);
  await atlas.click();
  await expect(detail.getByRole('link', { name: 'View job description' })).toHaveAttribute('href', 'https://demo.rolewatch.test/jobs/data');
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
  await expect(atlas).toHaveCount(0);
  await nav.getByRole('link', { name: 'Applications' }).click();
  await expect(atlas).toContainText('Submitted');
  await expect(atlas).toContainText('Status updated');
  await atlas.click();
  await detail.getByRole('combobox', { name: 'Job status' }).selectOption('Decided not to apply');
  await expect(skipDialog).toBeVisible();
  await skipDialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');

  await nav.getByRole('link', { name: 'Job inbox' }).click();
  const indexWorks = page.getByRole('button', { name: /Index Works.*Senior Knowledge Systems Engineer/ });
  await indexWorks.click();
  await expect(detail.getByRole('heading', { name: 'Senior Knowledge Systems Engineer' })).toBeVisible();
  const response = await page.request.get(origin + '/api/jobs/browse?workspace=demo&queue=review');
  const job = (await response.json()).jobs.find(({ company }) => company === 'Index Works');
  expect(job).toBeTruthy();
  const update = await page.request.put(origin + `/api/jobs/${job.id}/application?workspace=demo`, { data: { status: 'Submitted' } });
  expect(update.ok()).toBeTruthy();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(indexWorks).toHaveCount(0);
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');

  // Both the Skip button and status selector ask first; cancellation and Escape do nothing.
  const harbor = page.getByRole('button', { name: /Harbor Analytics.*Principal Data Engineer/ });
  await harbor.click();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await expect(skipDialog).toBeVisible();
  await skipDialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(harbor).toBeVisible();
  await detail.getByRole('combobox', { name: 'Job status' }).selectOption('Decided not to apply');
  await expect(skipDialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(skipDialog).toHaveCount(0);
  await expect(harbor).toBeVisible();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  const skipReason = skipDialog.getByRole('combobox', { name: /Reason/ });
  await expect(skipReason.locator('optgroup')).toHaveCount(0);
  await expect(skipReason.getByRole('option')).toHaveText([
    'No reason', "Can't work from my country", 'Job is not remote', 'Wrong job location',
    'Employer is in my country', 'Pay below my minimum', "Work isn't a fit", 'Missing required skills',
  ]);
  await skipReason.selectOption({ label: "Can't work from my country" });
  await skipDialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(harbor).toHaveCount(0);
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(harbor).toBeVisible();
  await harbor.click();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await skipReason.selectOption({ label: 'Job is not remote' });
  await skipDialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(harbor).toHaveCount(0);
  await nav.getByRole('link', { name: 'Skipped' }).click();
  await harbor.click();
  await detail.getByRole('button', { name: 'Restore with reason' }).click();
  await restoreDialog.getByRole('combobox', { name: /Reason/ }).selectOption('changed-mind');
  await restoreDialog.getByRole('button', { name: 'Restore to inbox' }).click();
  await expect(harbor).toHaveCount(0);

  // Undo a screened restore, then exercise the one-click restore and original evidence.
  await nav.getByRole('link', { name: 'Screened out' }).click();
  const excluded = page.getByRole('button', { name: /Bright SaaS.*Senior Product Engineer/ });
  await excluded.click();
  await expect(detail.getByText('Build billing and account settings', { exact: true })).toBeVisible();
  await detail.getByRole('button', { name: 'Restore with reason' }).click();
  await restoreDialog.getByRole('combobox', { name: /Reason/ }).selectOption('work-relevant');
  await restoreDialog.getByRole('button', { name: 'Restore to inbox' }).click();
  await expect(excluded).toHaveCount(0);
  const feedbackBeforeUndo = await page.request.get(origin + '/api/screening-feedback?workspace=demo');
  expect((await feedbackBeforeUndo.json()).entries.some((entry) => entry.reason === 'work-relevant' && entry.evidence.evidence.length > 0)).toBeTruthy();
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(excluded).toBeVisible();
  await excluded.click();
  await detail.getByRole('button', { name: 'Restore to inbox', exact: true }).click();
  await expect(excluded).toHaveCount(0);
  await nav.getByRole('link', { name: 'Job inbox' }).click();
  await excluded.click();
  await detail.getByText('Original screening before restore').click();
  await expect(detail.getByText('Build billing and account settings', { exact: true })).toBeVisible();

  await nav.getByRole('link', { name: 'Screening feedback' }).click();
  await expect(page.getByText('Skipped · Job is not remote', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('I changed my mind').first()).toBeVisible();
  await expect(page.getByText('The work is relevant to me')).toHaveCount(0);
  await expect(page.getByText(/Decision evidence:/).first()).toBeVisible();

  // A decision made in a second tab must not be overwritten by an older dialog.
  await nav.getByRole('link', { name: 'Job inbox' }).click();
  await harbor.click();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await expect(skipDialog).toBeVisible();
  const secondTab = await page.context().newPage();
  await secondTab.goto(origin);
  const secondJob = secondTab.getByRole('button', { name: /Harbor Analytics.*Principal Data Engineer/ });
  await secondJob.click();
  await secondTab.getByRole('complementary', { name: 'Job details' }).getByRole('button', { name: 'Mark applied' }).click();
  await expect(secondJob).toHaveCount(0);
  const stale = page.waitForResponse((response) => response.url().includes('/skip') && response.request().method() === 'POST');
  await skipDialog.getByRole('button', { name: 'Skip role' }).click();
  expect((await stale).status()).toBe(409);
  await expect(page.getByRole('alert').filter({ hasText: 'This job has changed' })).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
  await secondTab.close();
});

test('workspace navigation only loads data shown in the destination', async ({ page }) => {
  const requested = [];
  page.on('request', request => requested.push(new URL(request.url())));
  const load = (path) => page.waitForResponse(response => new URL(response.url()).pathname === path);

  const summary = load('/api/runs/latest');
  await page.goto(origin);
  await summary;
  expect(requested.some(url => url.pathname === '/api/runs')).toBe(false);
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  requested.length = 0;
  for (const [link, name, path] of [
    [nav, 'Setup', '/api/criteria'],
    [page, 'Résumé & skills', '/api/profile'],
    [nav, 'Screening feedback', '/api/screening-feedback'],
  ]) {
    const start = requested.length;
    const response = load(path);
    await link.getByRole('link', { name, exact: true }).click();
    expect((await response).ok()).toBe(true);
    expect(requested.slice(start).some(url => url.pathname.startsWith('/api/runs'))).toBe(false);
  }
  await page.goBack();
  await expect(page).toHaveURL(/view=profile/);
  await page.goForward();
  await expect(page).toHaveURL(/view=feedback/);
  const returnSummary = load('/api/runs/latest');
  await nav.getByRole('link', { name: 'Job inbox' }).click();
  await returnSummary;
  const start = requested.length;
  const ranking = load('/api/baseline');
  await expect(page.locator('.list-heading').getByRole('link', { name: 'Ranking history' })).toBeVisible();
  await nav.getByRole('link', { name: 'Ranking history' }).click();
  expect((await ranking).ok()).toBe(true);
  expect(requested.slice(start).some(url => url.pathname.startsWith('/api/runs'))).toBe(false);

  const history = load('/api/runs');
  await nav.getByRole('link', { name: 'Search runs', exact: true }).click();
  expect((await history).ok()).toBe(true);
  expect(requested.some(url => url.searchParams.has('_rsc'))).toBe(false);
});

const pollingJob = {
  id: 'polling-fixture', version: 'a'.repeat(64), title: 'Data Engineer', company: 'Example',
  status: 'Not applied yet', evidence: [], profile_facts: [], uncertainties: [],
};

const browseResponse = jobs => ({
  jobs, total: jobs.length, first_detail: jobs[0], totals: {}, facets: { title: [], place: [], status: [] },
});

const runSummary = watching => ({
  watching,
  latest: { phase: 'ready', created_at: '2026-11-24T12:00:00Z', finished_at: null, source_failure_count: 0 },
});

test('Setup keeps the schedule in one place and works on mobile with a keyboard', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let times = [];
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'PUT') times = route.request().postDataJSON().times;
    return route.fulfill({ json: { times } });
  });
  await page.goto(origin + '/?view=activity');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  await expect(nav.getByRole('link', { name: 'Search runs' })).toHaveAttribute('aria-current', 'page');
  await expect(nav.getByRole('group', { name: 'Work' })).toBeVisible();
  await expect(nav.getByRole('group', { name: 'Insights' }).getByRole('link', { name: 'Ranking history' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save schedule' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Manage schedule' }).click();
  await expect(page).toHaveURL(/view=schedule/);
  await expect(nav.getByRole('link', { name: 'Setup', exact: true })).toHaveAttribute('aria-current', 'page');
  const tabs = page.getByRole('navigation', { name: 'Setup' });
  await expect(tabs.getByRole('link', { name: 'Schedule' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
  const input = page.getByLabel('Daily times · São Paulo');
  await input.fill('09:00');
  await input.press('Tab');
  await expect(page.getByRole('button', { name: 'Save schedule' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByText('Scheduled daily at 09:00.')).toBeVisible();
  await input.fill('');
  await page.getByRole('button', { name: 'Save schedule' }).click();
  await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('the inbox guides a first search through a failure and a successful empty result', async ({ page }) => {
  let phase = null;
  let dismissed = false;
  let briefSaved = false;
  let hasEvidence = false;
  await page.route('**/api/criteria', async route => {
    if (route.request().method() !== 'PUT') return route.continue();
    const response = await route.fetch();
    briefSaved = response.ok();
    return route.fulfill({ response });
  });
  await page.route('**/api/profile', async route => {
    if (route.request().method() !== 'PUT') return route.continue();
    const response = await route.fetch();
    hasEvidence = response.ok() && (await response.json()).facts.length > 0;
    return route.fulfill({ response });
  });
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([]) }));
  await page.route('**/api/runs/latest*', route => {
    const summary = runSummary(phase === 'queued');
    const onboarding = {
      brief_saved: briefSaved, has_evidence: hasEvidence,
      search_completed: phase === 'ready', hidden: dismissed || phase === 'ready',
    };
    return route.fulfill({ json: { ...summary, onboarding, latest_search: phase ? { ...summary.latest, phase } : null } });
  });
  await page.route('**/api/runs', route => {
    phase = 'queued';
    return route.fulfill({ json: { id: 'first-search' } });
  });
  await page.route('**/api/onboarding/dismiss', route => {
    dismissed = true;
    return route.fulfill({ json: { hidden: true } });
  });
  await page.goto(origin);
  const checklist = page.getByRole('region', { name: 'Get started' });
  await expect(checklist.getByRole('link', { name: 'Confirm your search brief' })).toHaveAttribute('href', '/?view=criteria');
  await expect(checklist.getByRole('link', { name: 'Add profile evidence' })).toHaveAttribute('href', '/?view=profile');
  const inbox = page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Job inbox' });
  await checklist.getByRole('link', { name: 'Confirm your search brief' }).click();
  await page.getByRole('button', { name: 'Save search brief' }).click();
  await expect(page.getByText('Search brief saved.')).toBeVisible();
  await inbox.click();
  await expect(checklist.getByText('Done', { exact: true })).toHaveCount(1);
  await checklist.getByRole('link', { name: 'Add profile evidence' }).click();
  await page.getByLabel('Add a skill').fill(`Python fixture ${Date.now()}`);
  await page.getByRole('button', { name: 'Add skill', exact: true }).click();
  await expect(page.getByText('Profile saved.')).toBeVisible();
  await inbox.click();
  await expect(checklist.getByText('Done', { exact: true })).toHaveCount(2);
  await checklist.getByRole('link', { name: 'Complete a search' }).click();
  const search = page.getByRole('button', { name: 'Run search', exact: true });
  await expect(search).toBeFocused();
  await search.click();
  await expect(search).toBeDisabled();
  await expect(checklist).toBeVisible();
  phase = 'error';
  await page.reload();
  await expect(page.getByText('The latest search failed.')).toBeVisible();
  await expect(search).toBeEnabled();
  await expect(checklist).toBeVisible();
  await checklist.getByRole('button', { name: 'Dismiss checklist' }).click();
  await page.reload();
  await expect(page.getByText('The latest search failed.')).toBeVisible();
  await expect(checklist).toHaveCount(0);
  phase = 'ready';
  await page.reload();
  await expect(page.getByText('The latest search finished with no roles to review.')).toBeVisible();
  await expect(checklist).toHaveCount(0);
  await page.goto(origin + '/?q=filtered');
  const empty = page.getByRole('heading', { name: 'No jobs match these filters' }).locator('..');
  await empty.getByRole('link', { name: 'Clear filters' }).click();
  await expect(page).not.toHaveURL(/q=filtered/);
});

test('runs explain partial results and group source failures with expandable details', async ({ page }) => {
  await page.route('**/api/runs', route => route.fulfill({ json: [{
    id: 'partial-search', kind: 'search', phase: 'partial', created_at: '2026-11-26T12:00:00Z',
    matches: 1, waiting_for_review: 0, failed_assessments: 1, pending_assessments: 0, source_checks: 8, new_versions: 2,
    source_failures: [
      { name: 'A', error: 'HTTPError: HTTP Error 429: Too Many Requests' },
      { name: 'B', error: 'HTTPError: HTTP Error 403: Forbidden' },
      { name: 'C', error: 'HTTPError: HTTP Error 404: Not Found' },
      { name: 'D', error: 'Client error 410 Gone' },
      { name: 'E', error: 'HTTP Error 503: Service Unavailable' },
      { name: 'F', error: 'TimeoutError: The read operation timed out' },
      { name: 'G', error: 'Unexpected response from /sources/429/jobs' },
    ],
  }] }));
  await page.goto(origin + '/?view=runs');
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

  await page.goto(origin);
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

  await page.goto(origin);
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
  const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';
  await page.goto(origin + '/?view=activity');
  const link = page.getByRole('link', { name: 'Search runs' });
  await expect(link).toHaveAttribute('aria-current', 'page');
  await expect(link).toHaveAttribute('href', '/?view=runs');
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
  const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';
  await page.goto(origin + '/?view=runs');
  await page.getByText('Run details', { exact: true }).click();
  const links = page.getByRole('list', { name: 'Posting links' });
  await expect(links.getByRole('link', { name: verified })).toHaveAttribute('href', verified);
  await expect(links.getByText('Fresh page content was unavailable.')).toBeVisible();
});
