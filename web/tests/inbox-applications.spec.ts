import { expect, test } from '@playwright/test';
import {
  mockLatestRun,
  mockBrowse,
  browseResponse,
  emptyMetadata,
  pollingJob,
  runSummary,
} from './responses.mjs';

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
  const job = {
    ...pollingJob,
    url: 'https://example.test/job/apply',
    posting_url: 'https://example.test/job/apply',
    outcome: 'plausible',
    posting_clicked_at: null as string | null,
    application_prompt_dismissed: false,
  };
  const submitted = { ...job, status: 'Submitted', status_changed_at: '2026-11-24T12:00:00Z' };
  let application: (typeof submitted & { posting_status?: 'Closed' }) | undefined;
  let submissionEvent: number | null = 42;
  const releaseSubmission = Promise.withResolvers<void>();
  const reload = Promise.withResolvers<void>();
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
  await page.route(`**/api/jobs/${job.id}`, async (route) => {
    if (application) await reload.promise;
    return route.fulfill({ json: application ?? job });
  });
  await context.route(job.posting_url, (route) => route.fulfill({ body: 'Application form' }));
  await page.route(`**/api/jobs/${job.id}/posting-click`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ action: 'open' });
    job.posting_clicked_at = '2026-11-24T12:00:00Z';
    return route.fulfill({
      json: {
        posting_clicked_at: job.posting_clicked_at,
        application_prompt_dismissed: false,
      },
    });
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
  await expect(question).toHaveCount(0);
  const popup = page.waitForEvent('popup');
  await jobPost.press('Enter');
  const posting = await popup;
  await expect(posting).toHaveURL(job.posting_url);
  await posting.close();
  await expect(card).toBeVisible();
  await expect(detail.getByText('Clicked Apply', { exact: true })).toBeVisible();
  const submittedMessage = detail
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
  try {
    await expect(card).toHaveCount(0);
    await expect(submittedMessage).toBeFocused();
    await expect(detail.getByRole('button', { name: 'Mark applied' })).toHaveCount(0);
  } finally {
    reload.resolve();
  }
  await page.keyboard.press('Tab');
  const undo = submittedMessage.getByRole('button', { name: 'Undo' });
  await expect(undo).toBeFocused();
  await undo.press('Enter');
  await expect(card).toBeVisible();
  await expect(
    page.getByRole('status').filter({ hasText: 'Application status restored' }),
  ).toBeVisible();
  submissionEvent = null;
  await yes.click();
  await expect(page.getByText('Application marked submitted')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Undo' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Status updated');
  await expect(card).toContainText('Submitted');
  await expect(card).not.toContainText('Role · Unclear');
  await detail.getByText(/^(Previous screening|Screening assessment)$/).click();
  await expect(detail.getByText('Role · Unclear', { exact: true })).toBeVisible();

  application = { ...submitted, posting_status: 'Closed' };
  await page.route('**/api/jobs/metadata?*', (route) =>
    route.fulfill({
      json: {
        ...emptyMetadata,
        facets: {
          ...emptyMetadata.facets,
          status: [{ value: 'Closed', count: 1 }],
        },
      },
    }),
  );
  await page.reload();
  await expect(card.getByText('Closed', { exact: true })).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Application stage' })).toHaveValue(
    'Submitted',
  );
  await expect(card.locator('time')).toContainText('Submitted');
  await page.locator('summary[aria-label="Status"]').click();
  await page.getByRole('checkbox', { name: /^Closed/ }).click();
  await expect(page).toHaveURL(/status=Closed/);
});

test('an earlier posting response preserves a dismissal from another tab', async ({
  page,
  context,
}) => {
  const job = {
    ...pollingJob,
    posting_url: 'https://example.test/job/apply',
    posting_clicked_at: null as string | null,
    application_prompt_dismissed: false,
  };
  const openStarted = Promise.withResolvers<void>();
  const releaseOpen = Promise.withResolvers<void>();
  const detailUrl = `/api/jobs/${job.id}`;
  await mockLatestRun(context, () => runSummary(false));
  await mockBrowse(context, () => [job]);
  await context.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await context.route(`**${detailUrl}`, (route) => route.fulfill({ json: job }));
  await context.route(job.posting_url, (route) => route.fulfill({ body: 'Application form' }));
  await context.route(`**${detailUrl}/posting-click`, async (route) => {
    const opening = route.request().postDataJSON().action === 'open';
    if (opening) {
      job.posting_clicked_at = '2026-11-24T12:00:00Z';
    } else {
      job.application_prompt_dismissed = true;
    }
    const click = {
      posting_clicked_at: job.posting_clicked_at,
      application_prompt_dismissed: job.application_prompt_dismissed,
    };
    if (opening) {
      openStarted.resolve();
      await releaseOpen.promise;
    }
    return route.fulfill({ json: click });
  });

  await page.goto('/inbox');
  const question = page.getByRole('group', { name: 'Did you apply?' });
  const popup = page.waitForEvent('popup');
  await page.getByRole('link', { name: /View job post/ }).click();
  await openStarted.promise;
  await (await popup).close();
  const other = await context.newPage();
  try {
    await other.goto('/inbox');
    const otherQuestion = other.getByRole('group', { name: 'Did you apply?' });
    await otherQuestion.getByRole('button', { name: 'No', exact: true }).click();
    await expect(otherQuestion).toHaveCount(0);

    const refreshed = page.waitForResponse((response) => response.url().endsWith(detailUrl));
    await page.bringToFront();
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
    expect((await (await refreshed).json()).application_prompt_dismissed).toBe(true);
    await expect(page.getByText('Clicked Apply', { exact: true })).toBeVisible();
    await expect(question).toHaveCount(0);

    const earlier = page.waitForResponse(`**${detailUrl}/posting-click`);
    releaseOpen.resolve();
    await (await earlier).finished();
    // Let the mutation's cache update render before checking that the question stays hidden.
    await page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    );
    await expect(question).toHaveCount(0);
  } finally {
    releaseOpen.resolve();
    await other.close();
  }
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
  await expect(statusField).toHaveValue('Stage unknown');
  await expect(page.getByRole('link', { name: /View job post/ })).toHaveCount(0);
  await statusField.selectOption('Interviewing');
  await updateStarted.promise;
  try {
    await nav.getByRole('link', { name: 'Settings' }).click();
    await nav.getByRole('link', { name: 'Applications' }).click();
    await expect(statusField).toHaveValue('Stage unknown');
  } finally {
    releaseUpdate.resolve();
  }
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toContainText('Interviewing');
  await expect(statusField).toHaveValue('Interviewing');
});

test('records an interview in Applications and keeps the stage when declined', async ({ page }) => {
  let job: typeof pollingJob & {
    posting_status?: 'Posting closed';
    closed_at_stage: string | null;
    application_event_id: number | null;
  } = { ...pollingJob, closed_at_stage: null, application_event_id: null };
  await mockLatestRun(page, () => runSummary(false));
  await page.route('**/api/jobs/browse?*', (route) => {
    const inInbox = new URL(route.request().url()).searchParams.get('queue') === 'review';
    return route.fulfill({
      json: browseResponse(inInbox === (job.status === pollingJob.status) ? [job] : []),
    });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    const update = route.request().postDataJSON();
    if (job.status === pollingJob.status) expect(update.status).toBe('Submitted');
    expect(update.expected_status).toBe(job.status);
    expect(update.expected_event_id).toBe(job.application_event_id);
    expect(route.request().method()).toBe('PATCH');
    job = {
      ...job,
      status: update.status,
      posting_status: update.status === 'Technical interview' ? 'Posting closed' : undefined,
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
  await expect(status).toHaveValue('Submitted');
  await expect(page.getByText('Location and compensation', { exact: true })).toBeVisible();
  await status.selectOption('Technical interview');
  await expect(page.getByText('Application status updated', { exact: true })).toBeVisible();
  await expect(card).toContainText('Technical interview · Posting closed');
  await expect(detail.getByText('Technical interview · Posting closed')).toBeVisible();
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
  await expect(detail.getByText('Declined by you · Final interview')).toBeVisible();

  await page.getByRole('button', { name: 'Edit closing stage' }).click();
  await expect(stage).toHaveValue('Final interview');
  await stage.selectOption('Technical interview');
  await dialog.getByRole('button', { name: 'Save outcome' }).click();
  await expect(card).toContainText('Declined by you · Technical interview');
});
