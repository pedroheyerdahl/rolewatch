import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
});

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
    await page.route('**/api/jobs/browse?*', (route) =>
      route.fulfill({ json: browseResponse([previousYear, currentYear]) }),
    );
    await page.route(`**/api/jobs/${previousYear.id}`, (route) =>
      route.fulfill({ json: previousYear }),
    );

    await page.goto('/app?queue=applications');
    await expect(page.getByRole('button', { name: /Data Engineer/ }).locator('time')).toContainText(
      '۱۴۰۴',
    );
    const currentDate = page.getByRole('button', { name: /Analytics Engineer/ }).locator('time');
    await expect(currentDate).toBeVisible();
    await expect(currentDate).not.toContainText('۱۴۰۵');
  });
});

test('opens the first job and refreshes the inbox after a submission', async ({ page }) => {
  const job = {
    ...pollingJob,
    url: 'https://example.test/job/apply',
    posting_url: 'https://example.test/job/apply',
    outcome: 'plausible',
  };
  const submitted = { ...job, status: 'Submitted', status_changed_at: '2026-11-24T12:00:00Z' };
  let application;
  let submissionEvent = 42;
  await page.route('**/api/runs/latest*', (route) =>
    route.fulfill({
      json: {
        watching: false,
        latest_search: null,
        onboarding: {
          brief_saved: false,
          has_evidence: false,
          search_completed: false,
          hidden: false,
        },
      },
    }),
  );
  await page.route('**/api/jobs/browse?*', (route) => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const visible = queue === 'applications' ? application : application ? null : job;
    return route.fulfill({ json: browseResponse(visible ? [visible] : []) });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) => {
    return route.fulfill({ json: application ?? job });
  });
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    const update = route.request().postDataJSON();
    if (update.status === 'Submitted') {
      expect(update.expected_status).toBe(job.status);
      application = submitted;
    } else {
      expect(update).toEqual({
        status: job.status,
        expected_status: 'Submitted',
        expected_event_id: 42,
      });
      application = null;
    }
    return route.fulfill({
      json: { status: update.status, event_id: application ? submissionEvent : 43 },
    });
  });

  await page.goto('/app');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const jobPost = detail.getByRole('link', { name: 'View job post (opens in a new tab)' });
  await expect(jobPost).toHaveAttribute('href', job.posting_url);
  await expect(jobPost).toHaveAttribute('target', '_blank');
  const submittedMessage = detail
    .getByRole('status')
    .filter({ hasText: 'Application marked submitted' });
  await detail.getByRole('button', { name: 'Mark applied' }).press('Enter');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await expect(card).toHaveCount(0);
  await expect(submittedMessage).toBeFocused();
  await page.keyboard.press('Tab');
  const undo = submittedMessage.getByRole('button', { name: 'Undo' });
  await expect(undo).toBeFocused();
  await undo.press('Enter');
  await expect(card).toBeVisible();
  await expect(
    page.getByRole('status').filter({ hasText: 'Application status restored' }),
  ).toBeVisible();
  submissionEvent = null;
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  await expect(page.getByText('Application marked submitted')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Undo' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Status updated');
  await expect(card).toContainText('Submitted');
  await expect(card).not.toContainText('Role · Unclear');
  await expect(detail.getByText('Role · Unclear', { exact: true })).toBeVisible();
});

test('a pending application update refreshes the job list and open details after navigation', async ({
  page,
}) => {
  let status = 'Submitted';
  const updateStarted = Promise.withResolvers();
  const releaseUpdate = Promise.withResolvers();
  const job = () => ({
    ...pollingJob,
    url: 'https://example.test/saved-form',
    posting_url: null,
    status,
  });
  await page.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse([job()]) }),
  );
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: job() }));
  await page.route(`**/api/jobs/${pollingJob.id}/application`, async (route) => {
    updateStarted.resolve();
    await releaseUpdate.promise;
    status = route.request().postDataJSON().status;
    return route.fulfill({ json: {} });
  });
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.goto('/app?queue=applications');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const statusField = page.getByRole('combobox', { name: 'Job status' });
  await expect(statusField).toHaveValue('Submitted');
  await expect(page.getByRole('link', { name: /View job post/ })).toHaveCount(0);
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

test('records an interview directly from the inbox and keeps the stage when declined', async ({
  page,
}) => {
  let job = { ...pollingJob, closed_at_stage: null, application_event_id: null };
  await page.route('**/api/runs/latest*', (route) => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', (route) => {
    const inInbox = new URL(route.request().url()).searchParams.get('queue') === 'review';
    return route.fulfill({
      json: browseResponse(inInbox === (job.status === pollingJob.status) ? [job] : []),
    });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    const update = route.request().postDataJSON();
    if (job.status === pollingJob.status) expect(update.status).toBe('Technical interview');
    expect(update.expected_status).toBe(job.status);
    expect(update.expected_event_id).toBe(job.application_event_id);
    expect(route.request().method()).toBe(update.status === 'Declined' ? 'PATCH' : 'PUT');
    job = {
      ...job,
      status: update.status,
      closed_at_stage: update.closed_at_stage ?? null,
      application_event_id: (job.application_event_id ?? 40) + 1,
    };
    return route.fulfill({ json: { status: job.status, event_id: job.application_event_id } });
  });

  await page.goto('/app');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  const status = page.getByRole('combobox', { name: 'Job status' });
  await expect(status).toHaveCount(0);
  await page.getByText('Set application status', { exact: true }).press('Enter');
  await status.selectOption('Technical interview');
  await expect(page.getByText('Application status updated', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Technical interview');
  await status.selectOption('Declined');
  const dialog = page.getByRole('dialog', { name: 'Declined by you' });
  const stage = dialog.getByRole('combobox', { name: 'Stage at close' });
  await expect(stage).toHaveValue('Technical interview');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(status).toHaveValue('Technical interview');

  await status.selectOption('Declined');
  await stage.selectOption('Final interview');
  await dialog.getByRole('button', { name: 'Save outcome' }).click();
  await expect(card).toContainText('Declined by you · Final interview');

  await page.getByRole('button', { name: 'Edit closing stage' }).click();
  await expect(stage).toHaveValue('Final interview');
  await stage.selectOption('Technical interview');
  await dialog.getByRole('button', { name: 'Save outcome' }).click();
  await expect(card).toContainText('Declined by you · Technical interview');
});

test('keeps legacy application controls until the API supports closing stages', async ({
  page,
}) => {
  let job = { ...pollingJob, status: 'Submitted' };
  await page.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse([job]) }),
  );
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    expect(route.request().method()).toBe('PUT');
    expect(route.request().postDataJSON()).toEqual({
      status: 'Rejected',
      expected_status: 'Submitted',
    });
    job = { ...job, status: 'Rejected' };
    return route.fulfill({ json: { status: 'Rejected', event_id: 41 } });
  });

  await page.goto('/app?queue=applications');
  const status = page.getByRole('combobox', { name: 'Job status' });
  await expect(status).toHaveValue('Submitted');
  await expect(status.getByRole('option', { name: 'Technical interview' })).toHaveCount(0);
  await expect(status.getByRole('option', { name: 'Declined by you' })).toHaveCount(0);
  await status.selectOption('Rejected');
  await expect(status).toHaveValue('Rejected');
  await expect(page.getByText('Stage at close', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Edit closing stage' })).toHaveCount(0);
});
