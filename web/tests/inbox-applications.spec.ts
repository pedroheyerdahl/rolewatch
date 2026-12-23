import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import {
  mockMatching,
  mockBrowse,
  browseResponse,
  pollingJob,
  matchingStatus,
  mockMetadata,
  filteredMetadata,
} from './responses.mjs';

test.beforeEach(({ page }) => mockMetadata(page));

test.describe('application dates in the Persian calendar', () => {
  test.use({ locale: 'fa-IR', timezoneId: 'Asia/Tehran' });

  test('cards keep the year for dates from the previous calendar year', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-03T12:00:00Z'));
    const previousYear = {
      ...pollingJob,
      status: 'Submitted',
      status_changed_at: '2026-03-18T12:00:00Z',
    };
    const currentYear = {
      ...previousYear,
      id: 'current-year',
      title: 'Analytics Engineer',
      status_changed_at: '2026-03-22T12:00:00Z',
    };
    await mockBrowse(page, () => [previousYear, currentYear]);
    await page.route(`**/api/jobs/${previousYear.id}`, (route) =>
      route.fulfill({ json: previousYear }),
    );

    await page.goto('/applications');
    await expect(page.getByRole('button', { name: /Data Engineer/ }).locator('time')).toContainText(
      '۱۴۰۴',
    );
    const currentDate = page.getByRole('button', { name: /Analytics Engineer/ }).locator('time');
    await expect(currentDate).toBeVisible();
    await expect(currentDate).not.toContainText('۱۴۰۵');
  });
});

test('opens the job post and confirms an undoable submission', async ({ page, context }) => {
  await page.clock.install();
  let revision = 0;
  const job = {
    ...pollingJob,
    url: 'https://example.test/job/apply',
    posting_url: 'https://example.test/job/apply',
    outcome: 'plausible',
    posting_clicked_at: null as string | null,
    application_prompt_dismissed: false,
  };
  const submitted = { ...job, status: 'Submitted', status_changed_at: '2026-11-24T12:00:00Z' };
  let application: typeof submitted | undefined;
  let submissionEvent: number | null = 42;
  const releaseSubmission = Promise.withResolvers<void>();
  await mockMatching(page, () => ({
    ...matchingStatus(false, String(revision)),
    onboarding: { brief_saved: false, has_evidence: false, search_completed: false, hidden: false },
  }));
  await page.route('**/api/jobs/browse?*', (route) => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const visible = queue === 'applications' ? application : application ? null : job;
    return route.fulfill({
      json: browseResponse(visible ? [visible] : [], false, String(revision)),
    });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: application ?? job }));
  await context.route(job.posting_url, (route) => route.fulfill({ body: 'Application form' }));
  await page.route(`**/api/jobs/${job.id}/posting-click`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ action: 'open' });
    job.posting_clicked_at = '2026-11-24T12:00:00Z';
    return route.fulfill({ json: { saved: true } });
  });
  await page.route(`**/api/jobs/${job.id}/application`, async (route) => {
    expect(route.request().method()).toBe('PATCH');
    const update = route.request().postDataJSON();
    if (update.status === 'Submitted') {
      expect(update.expected_status).toBe(job.status);
      await releaseSubmission.promise;
      application = submitted;
    } else {
      expect(update).toEqual({
        status: job.status,
        expected_status: 'Submitted',
        expected_event_id: 42,
      });
      application = undefined;
      job.posting_clicked_at = null;
    }
    return route.fulfill({
      json: { status: update.status, event_id: application ? submissionEvent : 43 },
    });
  });

  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const jobPost = detail.getByRole('link', { name: 'View job post (opens in a new tab)' });
  const card = page.getByRole('button', { name: /Data Engineer/ });
  const question = detail.getByRole('group', { name: 'Did you apply?' });
  await expect(detail.getByRole('button', { name: 'Skip', exact: true })).toHaveClass('quiet');
  await expect(question).toHaveCount(0);
  const popup = page.waitForEvent('popup');
  await jobPost.press('Enter');
  const posting = await popup;
  await expect(posting).toHaveURL(job.posting_url);
  await posting.close();
  await expect(card).toBeVisible();
  await expect(detail.getByText('Opened job post', { exact: true })).toBeVisible();
  const submittedMessage = page
    .getByRole('region', { name: 'Job inbox' })
    .getByRole('status')
    .filter({ hasText: 'Application marked submitted' });
  await expect(question.getByRole('heading', { name: 'Did you apply?' })).toBeFocused();
  const yes = question.getByRole('button', { name: 'Yes', exact: true });
  await page.keyboard.press('Tab');
  await expect(yes).toBeFocused();
  await page.keyboard.press('Enter');
  try {
    await expect(yes).toBeDisabled();
    await expect(question.getByRole('button', { name: 'No', exact: true })).toBeDisabled();
  } finally {
    releaseSubmission.resolve();
  }
  await expect(submittedMessage).toBeFocused();
  await expect(card).toHaveCount(0);
  await expect(detail).toHaveCount(0);
  await page.keyboard.press('Tab');
  const undo = submittedMessage.getByRole('button', { name: 'Undo' });
  await expect(undo).toBeFocused();
  await undo.press('Enter');
  await expect(card).toBeVisible();
  await expect(
    page.getByRole('status').filter({ hasText: 'Application status restored' }),
  ).toBeVisible();
  await expect(question).toHaveCount(0);
  await expect(detail.getByText('Opened job post', { exact: true })).toHaveCount(0);
  submissionEvent = null;
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  await expect(page.getByText('Application marked submitted')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Undo' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Status updated');
  await expect(card).toContainText('Submitted');
  await expect(card).not.toContainText('Role · Unclear');
  await detail.getByText(/^(Previous screening|Screening assessment)$/).click();
  await expect(detail.getByText('Role · Unclear', { exact: true })).toBeVisible();

  application = { ...submitted, posting_status: 'Closed' };
  revision++;
  await page.route('**/api/jobs/metadata?scope=filtered&*', (route) =>
    route.fulfill({ json: filteredMetadata(1, { status: [{ value: 'Closed', count: 1 }] }) }),
  );
  await page.clock.fastForward(31_000);
  await expect(card.getByText('Closed', { exact: true })).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Application stage' })).toHaveText('Submitted');
  await expect(card.locator('time')).toContainText('Submitted');
  await page.locator('summary[aria-label="Status"]').click();
  await page.getByRole('checkbox', { name: /^Closed/ }).click();
  await expect(page).toHaveURL(/status=Closed/);
  await page.goBack();
  await expect(page).toHaveURL('/applications');
  application = submitted;
  revision++;
  await page.clock.fastForward(31_000);
  await expect(card.getByText('Closed', { exact: true })).toHaveCount(0);
});

test('a pending application update refreshes the job list and open details after navigation', async ({
  page,
}) => {
  let status = 'Stage unknown';
  const updateStarted = Promise.withResolvers<void>();
  const releaseUpdate = Promise.withResolvers<void>();
  const job = () => ({
    ...pollingJob,
    url: 'https://example.test/saved-form',
    posting_url: null,
    status,
  });
  await mockBrowse(page, () => [job()]);
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: job() }));
  await page.route(`**/api/jobs/${pollingJob.id}/application`, async (route) => {
    expect(route.request().postDataJSON().expected_status).toBe('Stage unknown');
    updateStarted.resolve();
    await releaseUpdate.promise;
    status = route.request().postDataJSON().status;
    return route.fulfill({ json: {} });
  });
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.goto('/applications');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const statusField = page.getByRole('combobox', { name: 'Job status' });
  await expect(statusField).toHaveText('Stage unknown');
  await expect(page.getByRole('link', { name: /View job post/ })).toHaveCount(0);
  await chooseOption(statusField, 'Interviewing');
  await updateStarted.promise;
  try {
    await nav.getByRole('link', { name: 'Settings' }).click();
    await nav.getByRole('link', { name: 'Applications' }).click();
    await expect(statusField).toHaveText('Stage unknown');
  } finally {
    releaseUpdate.resolve();
  }
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toContainText('Interviewing');
  await expect(statusField).toHaveText('Interviewing');
});

test('records an interview in Applications and keeps the stage when declined', async ({ page }) => {
  let job = pollingJob;
  let failDetailRefresh = false;
  const reads = { browse: 0, detail: 0, counts: 0 };
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/api/jobs/browse') reads.browse++;
    if (url.pathname === `/api/jobs/${job.id}`) reads.detail++;
    if (url.pathname === '/api/jobs/metadata' && url.searchParams.get('scope') === 'queues')
      reads.counts++;
  });
  await mockMatching(page);
  await page.route('**/api/jobs/browse?*', (route) => {
    const inInbox = new URL(route.request().url()).searchParams.get('queue') === 'review';
    return route.fulfill({
      json: browseResponse(inInbox === (job.status === pollingJob.status) ? [job] : []),
    });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill(
      failDetailRefresh
        ? { status: 503, json: { detail: 'Details temporarily unavailable' } }
        : { json: job },
    ),
  );
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    const update = route.request().postDataJSON();
    if (job.status === pollingJob.status) expect(update.status).toBe('Submitted');
    expect(update.expected_status).toBe(job.status);
    expect(update.expected_event_id).toBe(job.application_event_id);
    expect(route.request().method()).toBe('PATCH');
    job = {
      ...job,
      status: update.status,
      posting_status: update.status === 'Technical interview' ? 'Posting closed' : null,
      closed_at_stage: update.closed_at_stage ?? null,
      application_event_id: (job.application_event_id ?? 40) + 1,
    };
    return route.fulfill({ json: { status: job.status, event_id: job.application_event_id } });
  });

  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  const status = page.getByRole('combobox', { name: /^(Job status|Application stage)$/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await page.getByRole('button', { name: 'Mark applied' }).click();
  await expect(page.getByText('Application marked submitted', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(status).toHaveText('Submitted');
  await expect(page.getByText('Location and compensation', { exact: true })).toBeVisible();
  const before = { ...reads };
  failDetailRefresh = true;
  await chooseOption(status, 'Technical interview');
  await expect(detail.getByText('Application status updated')).toBeVisible();
  await expect(detail.getByText('Details temporarily unavailable')).toBeVisible();
  await expect(status).toHaveText('Submitted');
  await expect(status).toBeDisabled();
  await expect(card).toContainText('Technical interview · Posting closed');
  expect(reads).toEqual({
    browse: before.browse + 1,
    detail: before.detail + 1,
    counts: before.counts + 1,
  });

  failDetailRefresh = false;
  await detail.getByRole('button', { name: 'Retry' }).click();
  await expect(detail.getByText('Technical interview · Posting closed')).toBeVisible();
  await expect(status).toBeEnabled();
  await chooseOption(status, 'Declined by you');
  const dialog = page.getByRole('dialog', { name: 'Declined by you' });
  const stage = dialog.getByRole('combobox', { name: 'Stage at close' });
  await expect(stage).toHaveText('Technical interview');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(status).toHaveText('Technical interview');

  await chooseOption(status, 'Declined by you');
  await chooseOption(stage, 'Final interview');
  await dialog.getByRole('button', { name: 'Save outcome' }).click();
  await expect(card).toContainText('Declined by you · Final interview');
  await expect(detail.getByText('Declined by you · Final interview')).toBeVisible();

  await page.getByRole('button', { name: 'Edit closing stage' }).click();
  await expect(stage).toHaveText('Final interview');
  await chooseOption(stage, 'Technical interview');
  await dialog.getByRole('button', { name: 'Save outcome' }).click();
  await expect(card).toContainText('Declined by you · Technical interview');

  await chooseOption(status, 'Not applied yet');
  await expect(card).toHaveCount(0);
  await expect(detail).toHaveCount(0);
});
