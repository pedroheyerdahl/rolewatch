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
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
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

  await nav.getByRole('link', { name: 'Skipped' }).click();
  await page.getByRole('link', { name: 'Screening feedback' }).click();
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

test('returning to the inbox refreshes the first job from a cached listing', async ({ page }) => {
  const initial = { ...pollingJob, title: 'Original title' };
  const updated = { ...initial, title: 'Updated title' };
  let job = initial;
  await page.route('**/api/runs/latest?*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/jobs/browse?*', route => {
    const includeDetail = new URL(route.request().url()).searchParams.has('include_first_detail');
    return route.fulfill({ json: { ...browseResponse([job]), first_detail: includeDetail ? job : null } });
  });
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({ json: job }));

  await page.goto(origin);
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('heading', { name: initial.title })).toBeVisible();
  await page.getByRole('link', { name: 'Search runs', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Recent runs' })).toBeVisible();

  job = { ...initial, title: 'Updated on back' };
  await page.goBack();
  await expect(detail.getByRole('heading', { name: job.title })).toBeVisible();

  await page.getByRole('link', { name: 'Search runs', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Recent runs' })).toBeVisible();
  job = updated;
  await page.getByRole('link', { name: /Job inbox/ }).click();
  await expect(page.getByRole('button', { name: /Updated title/ })).toBeVisible();
  await expect(detail.getByRole('heading', { name: updated.title })).toBeVisible();
});

test('switching jobs cancels the previous detail request on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const first = { ...pollingJob, id: 'first-role', title: 'First role' };
  const second = { ...pollingJob, id: 'second-role', title: 'Second role' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => {
    expect(new URL(route.request().url()).searchParams.has('include_first_detail')).toBe(false);
    return route.fulfill({ json: browseResponse([first, second]) });
  });
  let releaseFirst;
  const firstReady = new Promise(resolve => { releaseFirst = resolve; });
  await page.route('**/api/jobs/first-role', async route => {
    await firstReady;
    await route.fulfill({ json: first });
  });
  await page.route('**/api/jobs/second-role', route => route.fulfill({ json: second }));

  await page.goto(origin);
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(page.locator('aside[aria-label="Job details"]')).toContainText('Select a job');
  const firstRequest = page.waitForRequest('**/api/jobs/first-role');
  await page.getByRole('button', { name: /First role/ }).click();
  await firstRequest;
  const cancelled = page.waitForEvent('requestfailed', request => request.url().endsWith('/api/jobs/first-role'));
  try {
    await page.getByRole('button', { name: /Second role/ }).click();
    expect((await cancelled).failure()?.errorText).toBe('net::ERR_ABORTED');
    await expect(detail.getByRole('heading', { name: 'Second role' })).toBeVisible();
  } finally {
    releaseFirst();
  }
});

test('job decision feedback and Undo stay in the queue that made the decision', async ({ page }) => {
  let skipped = false;
  const currentJob = () => ({ ...pollingJob, status: skipped ? 'Decided not to apply' : pollingJob.status });
  const restoreStarted = Promise.withResolvers();
  const releaseRestore = Promise.withResolvers();
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    return route.fulfill({ json: browseResponse(skipped === (queue === 'skipped') ? [currentJob()] : []) });
  });
  await page.route(`**/api/jobs/${pollingJob.id}/*`, async route => {
    const action = new URL(route.request().url()).pathname.split('/').at(-1);
    if (action === 'restore') {
      restoreStarted.resolve();
      await releaseRestore.promise;
    }
    skipped = action === 'skip';
    return route.fulfill({ json: { decision_id: 1 } });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: currentJob() }));
  await page.route('**/api/profile', route => route.fulfill({ json: { facts: [], languages: [] } }));
  await page.goto(origin);
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const moved = page.getByRole('status').filter({ hasText: 'Moved to Skipped.' });
  const skip = async () => {
    await page.getByRole('button', { name: 'Skip', exact: true }).click();
    await page.getByRole('button', { name: 'Skip role', exact: true }).click();
    await expect(moved).toBeVisible();
  };
  const undo = page.getByRole('button', { name: 'Undo', exact: true });
  await skip();
  await undo.click();
  await expect(page.getByRole('status').filter({ hasText: 'Decision undone.' })).toBeVisible();
  await skip();
  await nav.getByRole('link', { name: 'Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Profile', exact: true })).toBeVisible();
  await expect(moved).toHaveCount(0);
  await expect(undo).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole('heading', { name: 'No jobs to review' })).toBeVisible();
  await expect(undo).toHaveCount(0);
  await nav.getByRole('link', { name: 'Skipped' }).click();
  const job = page.getByRole('button', { name: /Data Engineer/ });
  await expect(job).toBeVisible();
  await expect(moved).toHaveCount(0);

  await page.getByRole('button', { name: 'Restore to inbox', exact: true }).click();
  await restoreStarted.promise;
  try {
    await nav.getByRole('link', { name: 'Job inbox' }).click();
    await expect(page.getByRole('heading', { name: 'No jobs to review' })).toBeVisible();
  } finally {
    releaseRestore.resolve();
  }
  await expect(job).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: 'Restored to Job inbox.' })).toHaveCount(0);
  await expect(undo).toHaveCount(0);
});

test('search preferences retry their own data and keep feedback and drafts local', async ({ page }) => {
  let loads = 0;
  let unavailable = true;
  await page.route('**/api/criteria', route => {
    if (route.request().method() === 'PUT') return route.fulfill({ json: route.request().postDataJSON() });
    loads += 1;
    if (unavailable) return route.fulfill({ status: 503, json: { detail: 'Search preferences temporarily unavailable.' } });
    return route.continue();
  });
  await page.goto(origin + '/?view=criteria');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(page.getByRole('alert').filter({ hasText: 'Search preferences temporarily unavailable.' })).toBeVisible();
  const failedLoads = loads;
  unavailable = false;
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(save).toBeVisible({ timeout: 5000 });
  expect(loads).toBe(failedLoads + 1);
  await save.click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await tabs.getByRole('link', { name: 'Profile' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeHidden();
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await page.getByLabel('Add Role titles').fill('Draft title');
  await page.getByLabel('Add Role titles').press('Enter');
  await tabs.getByRole('link', { name: 'Profile' }).click();
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await expect(page.getByRole('button', { name: 'Remove Draft title from Role titles' })).toBeVisible();
});

test('a pending application update refreshes the job list and open details after navigation', async ({ page }) => {
  let status = 'Submitted';
  const updateStarted = Promise.withResolvers();
  const releaseUpdate = Promise.withResolvers();
  const job = () => ({ ...pollingJob, status });
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([job()]) }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: job() }));
  await page.route(`**/api/jobs/${pollingJob.id}/application`, async route => {
    updateStarted.resolve();
    await releaseUpdate.promise;
    status = route.request().postDataJSON().status;
    return route.fulfill({ json: {} });
  });
  await page.route('**/api/profile', route => route.fulfill({ json: { facts: [], languages: [] } }));
  await page.goto(origin + '/?queue=applications');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const statusField = page.getByRole('combobox', { name: 'Job status' });
  await statusField.selectOption('Interviewing');
  await updateStarted.promise;
  try {
    await nav.getByRole('link', { name: 'Settings' }).click();
    await nav.getByRole('link', { name: 'Applications' }).click();
    await expect(statusField).toHaveValue('Submitted');
  } finally {
    releaseUpdate.resolve();
  }
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toContainText('Interviewing');
  await expect(statusField).toHaveValue('Interviewing');
});

test('Settings keeps the schedule in one place and works on mobile with a keyboard', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let schedule = { times: [] };
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'PUT') schedule = route.request().postDataJSON();
    const next_run = schedule.mode === 'cron' ? `${date}T09:00:00-03:00` : undefined;
    return route.fulfill({ json: { ...schedule, next_run } });
  });
  const date = new Date(Date.now() + 2 * 864e5).toISOString().slice(0, 10);
  await page.goto(origin + '/?view=activity');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  await expect(page.getByRole('heading', { name: 'Search runs' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Job inbox' })).toBeVisible();
  await expect(nav.getByText('Work', { exact: true })).toHaveCount(0);
  await expect(nav.getByRole('group', { name: 'Insights' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save schedule' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Manage schedule' }).click();
  await expect(page).toHaveURL(/view=schedule/);
  await expect(page.getByRole('heading', { level: 1, name: 'Schedule' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Settings', exact: true })).toHaveAttribute('aria-current', 'page');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link', { name: 'Schedule' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
  const frequency = page.getByLabel('Frequency');
  const save = page.getByRole('button', { name: 'Save schedule' });
  await frequency.selectOption('daily');
  await page.getByLabel('Time 1', { exact: true }).fill('09:00');
  await page.getByRole('button', { name: 'Add time' }).click();
  await page.getByLabel('Time 2', { exact: true }).fill('17:30');
  await save.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByText('Scheduled daily at 09:00, 17:30.')).toBeVisible();
  await frequency.selectOption('weekly');
  await expect(save).toBeDisabled();
  await page.getByRole('checkbox', { name: 'Monday' }).check();
  await page.getByRole('checkbox', { name: 'Wednesday' }).check();
  await save.click();
  await expect(page.getByText('Searches on Monday, Wednesday at 09:00.')).toBeVisible();
  await frequency.selectOption('interval');
  await page.getByLabel('Hours between searches').fill('4');
  await page.getByLabel('First search date').fill(date);
  await page.getByLabel('First search time').fill('14:20');
  await save.click();
  await expect(page.getByText(`Searches every 4 hours starting on ${date} at 14:20.`)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('First search time')).toHaveValue('14:20');
  await frequency.selectOption('once');
  await page.getByLabel('Date', { exact: true }).fill(date);
  await page.getByLabel('Time', { exact: true }).fill('18:00');
  await save.click();
  await expect(page.getByText(`One-time search on ${date} at 18:00.`)).toBeVisible();
  await frequency.selectOption('cron');
  await page.getByLabel('Cron expression').fill('0 9 * * MON-FRI');
  await save.click();
  await expect(page.getByText(/Next scheduled search.*9:00 AM/)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Cron expression')).toHaveValue('0 9 * * MON-FRI');
  await frequency.selectOption('paused');
  await save.click();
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
  const markEvidence = async route => {
    if (route.request().method() !== 'PUT') return route.continue();
    const response = await route.fetch();
    hasEvidence = response.ok() && (await response.json()).facts.length > 0;
    return route.fulfill({ response });
  };
  await page.route('**/api/profile', markEvidence);
  await page.route('**/api/profile/resume', markEvidence);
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
  await expect(checklist.getByRole('link', { name: 'Review search preferences' })).toHaveAttribute('href', '/?view=criteria&onboarding=1');
  await expect(checklist.getByRole('button', { name: 'Run first search' })).toBeDisabled();
  await checklist.getByRole('link', { name: 'Open profile builder' }).click();
  await expect(page).toHaveURL(/view=profile&onboarding=1/);
  const experience = 'Built production retrieval services and shipped a hybrid search API.';
  const document = await page.context().newPage();
  await document.setContent(`<main style="font: 14px sans-serif">${[
    'Work History', 'Staff Engineer', 'Example Co, Remote 2020 – Present', `• ${experience}`,
    'Developer', 'Example Studio', 'Jan 2018 - Dec 2019', '• Developed data services for the reporting team.',
    'Skills', 'Data platforms: Python, Qdrant', 'Education', 'Example University', 'BSc Computer Science',
    'Certifications', 'AWS Solutions Architect', 'Languages: English (fluent)',
  ].map(line => `<div>${line}</div>`).join('')}</main>`);
  const resume = await document.pdf({ format: 'A4' });
  await document.close();
  await page.locator('input[type=file]').setInputFiles({ name: 'resume.pdf', mimeType: 'application/pdf', buffer: resume });
  await expect(page.getByRole('heading', { name: 'Review résumé' })).toBeVisible();
  expect((await (await page.request.get(origin + '/api/profile')).json()).work_history ?? []).toHaveLength(0);
  await expect(page.getByRole('region', { name: 'Work history' }).getByRole('group', { name: 'Staff Engineer', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Import résumé' }).click();
  await expect(page.getByText(/Résumé imported/)).toBeVisible();
  const workHistory = page.getByRole('region', { name: 'Work history' });
  const staffRole = workHistory.getByRole('group', { name: 'Staff Engineer', exact: true });
  await expect(staffRole.getByLabel('Role title')).toHaveValue('Staff Engineer');
  await expect(staffRole.getByLabel('Company')).toHaveValue('Example Co');
  await expect(staffRole.getByLabel('Location')).toHaveValue('Remote');
  await expect(staffRole.getByLabel('Dates')).toHaveValue('2020 – Present');
  await expect(staffRole.getByLabel('Responsibilities')).toHaveValue(experience);
  await expect(workHistory.getByRole('group', { name: 'Developer', exact: true }).getByLabel('Company')).toHaveValue('Example Studio');
  const importedSkill = page.getByRole('button', { name: 'Remove Qdrant', exact: true });
  await expect(importedSkill).toBeVisible();
  await expect(importedSkill.locator('..')).toHaveText(/^Qdrant\s*×$/);
  await expect(page.getByRole('region', { name: 'Education' }).getByLabel('School')).toHaveValue('Example University');
  await expect(page.getByRole('region', { name: 'Certifications' }).getByLabel('Certification')).toHaveValue('AWS Solutions Architect');
  await expect(page.getByRole('button', { name: 'Remove language english' })).toBeVisible();
  await expect(workHistory.getByRole('checkbox')).toHaveCount(0);
  await staffRole.getByLabel('Company').fill('Example Co Ltd');
  await page.getByLabel('Add a language').fill('French');
  await page.getByRole('button', { name: 'Add language', exact: true }).click();
  await page.getByRole('button', { name: 'Remove language english' }).click();
  await page.getByRole('button', { name: 'Save profile' }).click();
  await expect(page.getByText('Profile saved.')).toBeVisible();
  const profile = await (await page.request.get(origin + '/api/profile')).json();
  expect(profile.work_history[0].company).toBe('Example Co Ltd');
  expect(profile.languages).toContain('french');
  expect(profile.languages).not.toContain('english');
  await page.route('**/api/profile/work-suggestions', route => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().postDataJSON()).toEqual({ prompt: 'Data platforms' });
    return route.fulfill({ json: { titles: ['Staff Engineer'], work: ['Build retrieval services'] } });
  });
  await page.getByRole('link', { name: 'Review search preferences' }).click();
  await expect(page).toHaveURL(/view=criteria&onboarding=1/);
  await page.getByLabel('Minimum · USD').fill('126000');
  await page.getByLabel('What kind of work would you like? (optional)').fill('Data platforms');
  await page.getByRole('button', { name: 'Suggest search targets' }).click();
  await expect(page.getByRole('button', { name: 'Remove Build retrieval services from Target responsibilities' })).toBeVisible();
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await expect(checklist.getByText('Done', { exact: true })).toHaveCount(2);
  const search = checklist.getByRole('button', { name: 'Run first search' });
  await search.click();
  await expect(checklist.getByRole('button', { name: 'Search in progress', exact: true })).toBeDisabled();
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

test('suggested targets remain editable drafts until preferences are saved', async ({ page }) => {
  let saves = 0;
  let saved;
  await page.route('**/api/criteria', async route => {
    if (route.request().method() === 'PUT') {
      saves += 1;
      saved = route.request().postDataJSON();
      return route.fulfill({ json: saved });
    }
    const response = await route.fetch();
    const criteria = await response.json();
    return route.fulfill({ json: { ...criteria, titles: ['Existing title'], skills: ['Existing work'], avoid: ['Sales'] } });
  });
  let releaseSuggestions;
  const pendingSuggestions = new Promise(resolve => { releaseSuggestions = resolve; });
  await page.route('**/api/profile/work-suggestions', async route => {
    await pendingSuggestions;
    return route.fulfill({ json: { titles: ['Suggested title'], work: ['Suggested work'] } });
  });
  await page.goto(origin + '/?view=companies');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link')).toHaveText(['Profile', 'Search preferences', 'Schedule']);
  await expect(tabs.getByRole('link', { name: 'Search preferences' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('heading', { name: 'Companies to watch' })).toBeVisible();
  await page.getByRole('button', { name: 'Suggest search targets' }).click();
  try {
    await expect(page.getByLabel('Add Role titles')).toBeDisabled();
    await expect(page.getByLabel('Add Target responsibilities')).toBeDisabled();
  } finally {
    releaseSuggestions();
  }
  await expect(page.getByRole('button', { name: 'Remove Suggested title from Role titles' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove Sales from Work to avoid' })).toBeVisible();
  expect(saves).toBe(0);
  await page.getByRole('button', { name: 'Remove Suggested work from Target responsibilities' }).click();
  await page.getByLabel('Add Target responsibilities').fill('Reviewed work');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect.poll(() => saves).toBe(1);
  expect(saved.skills).toEqual(['Reviewed work']);
  expect(saved.avoid).toEqual(['Sales']);
});

test('settings adds repeatable authorization, skill gaps, and company controls', async ({ page }) => {
  await page.goto(origin + '/?view=criteria');
  const country = page.getByRole('combobox', { name: 'Choose an authorized country' });
  const minimumPay = page.getByLabel('Minimum · USD');
  const minimumBefore = Number(await minimumPay.inputValue());
  await page.getByRole('slider', { name: 'Adjust minimum pay' }).press('ArrowRight');
  await expect(minimumPay).toHaveValue(String(minimumBefore + 1000));
  await expect(country).toHaveCount(0);
  for (const code of ['CA', 'GB']) {
    await page.getByRole('button', { name: 'Add country' }).click();
    await country.selectOption(code);
    await expect(page.getByRole('button', { name: `Remove ${code} authorization` })).toBeVisible();
  }
  await page.locator('.location-picker summary').press('Enter');
  const locationSearch = page.getByLabel('Search countries or regions');
  const regions = page.getByRole('group', { name: 'Regions', exact: true });
  const subregions = page.getByRole('group', { name: 'Subregions', exact: true });
  await expect(regions.getByRole('checkbox')).toHaveCount(6);
  await expect(regions.getByRole('checkbox', { name: 'Americas', exact: true })).toBeVisible();
  await expect(subregions.getByRole('checkbox', { name: 'South America', exact: true })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Latin America', exact: true })).toHaveCount(0);
  await expect(page.getByRole('checkbox', { name: 'Europe, Middle East and Africa', exact: true })).toHaveCount(0);
  await locationSearch.fill('Brazil');
  await page.getByRole('checkbox', { name: 'Brazil', exact: true }).check();
  await locationSearch.fill('Europe');
  await regions.getByRole('checkbox', { name: 'Europe', exact: true }).check();
  await locationSearch.fill('Northern America');
  await subregions.getByRole('checkbox', { name: 'Northern America', exact: true }).check();
  await page.getByLabel('How to use these locations').selectOption('exclude');
  await page.getByRole('checkbox', { name: 'Full-time', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Part-time', exact: true }).check();
  await page.getByLabel('Exclude job postings written in').selectOption('pt');
  await page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' }).check();
  const work = page.getByLabel('Add Target responsibilities');
  await work.fill('Own data platforms');
  await work.press('Enter');
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Remove CA authorization' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove GB authorization' })).toBeVisible();
  await expect(page.locator('.location-picker summary')).toHaveText('Brazil, Europe, Northern America');
  await expect(page.getByLabel('How to use these locations')).toHaveValue('exclude');
  await expect(page.getByRole('checkbox', { name: 'Full-time', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Part-time', exact: true })).toBeChecked();
  await expect(page.getByRole('button', { name: 'Remove Portuguese language exclusion' })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' })).toBeChecked();
  await page.locator('.location-picker summary').click();
  await page.getByRole('button', { name: 'Anywhere', exact: true }).click();
  await expect(page.locator('.location-picker summary')).toHaveText('Anywhere');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await tabs.getByRole('link', { name: 'Profile', exact: true }).click();
  await page.getByLabel('Add a skill', { exact: true }).fill('TypeScript');
  await page.getByRole('button', { name: 'Add skill', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Remove TypeScript', exact: true })).toBeVisible();
  await page.getByLabel('Add a missing skill').fill('COBOL');
  await page.getByRole('button', { name: 'Add missing skill' }).click();
  const missingSkill = page.getByRole('button', { name: 'Remove missing skill COBOL' });
  await expect(missingSkill.locator('..')).toHaveText(/^COBOL\s*×$/);
  await missingSkill.click();
  await expect(missingSkill).toHaveCount(0);
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await page.getByLabel('Company name').fill('Example Hiring Fixture');
  await page.getByLabel('Careers or job URL').fill('https://jobs.lever.co/example-hiring-fixture');
  await page.getByRole('button', { name: 'Watch company' }).click();
  await expect(page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' })).toBeVisible();
  await page.getByLabel('Company to block').fill('Example Blocked Fixture');
  await page.getByRole('button', { name: 'Block company' }).click();
  await expect(page.getByRole('button', { name: 'Unblock example blocked fixture' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Unblock example blocked fixture' })).toBeVisible();
  await page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' }).click();
  await expect(page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' })).toHaveCount(0);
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
  let delayBrowse = false;
  let markBrowsePending;
  let releaseBrowse;
  const browsePending = new Promise(resolve => { markBrowsePending = resolve; });
  const holdBrowse = new Promise(resolve => { releaseBrowse = resolve; });
  const review = { ...pollingJob, review_pending: true, review_question: 'Confirm the fit?' };
  const match = { ...pollingJob, outcome: 'plausible', reason: 'Reassessment complete' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(state === 'queued') }));
  await page.route('**/api/jobs/browse?*', async route => {
    const json = browseResponse(state === 'review' ? [review] : state === 'complete' ? [match] : []);
    if (delayBrowse) {
      delayBrowse = false;
      markBrowsePending();
      await holdBrowse;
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

  await page.goto(origin);
  await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Keep job' }).click();
  await expect(page.getByRole('heading', { name: 'No jobs to review' })).toBeVisible();
  await expect(page.getByText('Updates in progress', { exact: true })).toBeVisible();

  try {
    delayBrowse = true;
    const activeSummary = page.waitForResponse('**/api/runs/latest?*');
    await page.clock.fastForward(4000);
    await browsePending;
    await (await activeSummary).finished();

    state = 'complete';
    await page.clock.fastForward(4000);
    await expect(page.getByText('Up to date', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
    const detail = page.getByRole('complementary', { name: 'Job details' });
    await expect(detail.getByText('Reassessment complete', { exact: true })).toBeVisible();
  } finally {
    releaseBrowse();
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
  const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';
  await page.goto(origin + '/?view=runs');
  await page.getByText('Run details', { exact: true }).click();
  const links = page.getByRole('list', { name: 'Posting links' });
  await expect(links.getByRole('link', { name: verified })).toHaveAttribute('href', verified);
  await expect(links.getByText('Fresh page content was unavailable.')).toBeVisible();
});
