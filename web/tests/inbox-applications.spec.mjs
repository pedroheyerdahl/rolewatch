import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: emptyMetadata }));
});

test('opens the first job and refreshes the inbox after a submission', async ({ page }) => {
  const job = { ...pollingJob, url: 'https://example.test/job/apply', posting_url: 'https://example.test/job/apply', outcome: 'plausible' };
  const submitted = { ...job, status: 'Submitted', status_changed_at: '2026-11-24T12:00:00Z' };
  let application;
  let submissionEvent = 42;
  await page.route('**/api/runs/latest*', route => route.fulfill({
    json: { watching: false, latest_search: null, onboarding: {
      brief_saved: false, has_evidence: false, search_completed: false, hidden: false,
    } },
  }));
  await page.route('**/api/jobs/browse?*', route => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const visible = queue === 'applications' ? application : application ? null : job;
    return route.fulfill({ json: browseResponse(visible ? [visible] : []) });
  });
  await page.route(`**/api/jobs/${job.id}`, route => {
    return route.fulfill({ json: application ?? job });
  });
  await page.route(`**/api/jobs/${job.id}/application`, route => {
    const update = route.request().postDataJSON();
    if (update.status === 'Submitted') {
      expect(update.expected_status).toBe(job.status);
      application = submitted;
    } else {
      expect(update).toEqual({ status: job.status, expected_status: 'Submitted', expected_event_id: 42 });
      application = null;
    }
    return route.fulfill({ json: { status: update.status, event_id: application ? submissionEvent : 43 } });
  });

  await page.goto('/');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('link', { name: 'View job description' })).toHaveAttribute('href', job.url);
  const status = detail.getByRole('combobox', { name: 'Job status' });
  await status.press('Space');
  await expect.poll(() => status.evaluate(element => element.matches(':open'))).toBe(true);
  await page.keyboard.press('Escape');
  await expect(status).toBeFocused();
  const submittedMessage = detail.getByRole('status').filter({ hasText: 'Application marked submitted' });
  await detail.getByRole('button', { name: 'Mark applied' }).press('Enter');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await expect(card).toHaveCount(0);
  await expect(submittedMessage).toBeFocused();
  await page.keyboard.press('Tab');
  const undo = submittedMessage.getByRole('button', { name: 'Undo' });
  await expect(undo).toBeFocused();
  await undo.press('Enter');
  await expect(card).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: 'Application status restored' })).toBeVisible();
  submissionEvent = null;
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  await expect(page.getByText('Application marked submitted')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Undo' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Status updated');
  await expect(card).toContainText('Role · Unclear');
});

test('a pending application update refreshes the job list and open details after navigation', async ({ page }) => {
  let status = 'Submitted';
  const updateStarted = Promise.withResolvers();
  const releaseUpdate = Promise.withResolvers();
  const job = () => ({ ...pollingJob, url: 'https://example.test/saved-form', posting_url: null, status });
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([job()]) }));
  await page.route(`**/api/jobs/${pollingJob.id}`, route => route.fulfill({ json: job() }));
  await page.route(`**/api/jobs/${pollingJob.id}/application`, async route => {
    updateStarted.resolve();
    await releaseUpdate.promise;
    status = route.request().postDataJSON().status;
    return route.fulfill({ json: {} });
  });
  await page.route('**/api/profile', route => route.fulfill({ json: { facts: [], languages: [] } }));
  await page.goto('/?queue=applications');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const statusField = page.getByRole('combobox', { name: 'Job status' });
  await expect(statusField).toHaveValue('Submitted');
  await expect(page.getByRole('link', { name: 'View job description' })).toHaveCount(0);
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
