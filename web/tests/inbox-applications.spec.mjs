import { expect, test } from '@playwright/test';
import { browseResponse, pollingJob } from './responses.mjs';

test('opens prefetched job details and refreshes the inbox after a submission', async ({ page }) => {
  const job = { ...pollingJob, url: 'https://example.test/job', outcome: 'plausible' };
  const submitted = { ...job, status: 'Submitted', status_changed_at: '2026-11-24T12:00:00Z' };
  let application;
  let detailRequests = 0;
  await page.route('**/api/jobs/browse?*', route => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const visible = queue === 'applications' ? application : application ? null : job;
    return route.fulfill({ json: browseResponse(visible ? [visible] : []) });
  });
  await page.route(`**/api/jobs/${job.id}`, route => {
    detailRequests += 1;
    return route.fulfill({ json: application ?? job });
  });
  await page.route(`**/api/jobs/${job.id}/application`, route => {
    expect(route.request().postDataJSON()).toMatchObject({ status: 'Submitted', expected_status: job.status });
    application = submitted;
    return route.fulfill({ json: { status: 'Submitted' } });
  });

  await page.goto('/');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('link', { name: 'View job description' })).toHaveAttribute('href', job.url);
  expect(detailRequests).toBe(0);
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await expect(card).toHaveCount(0);
  await page.getByRole('link', { name: 'Applications' }).click();
  await expect(card).toContainText('Status updated');
});
