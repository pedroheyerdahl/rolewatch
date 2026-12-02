import { expect, test } from '@playwright/test';
import { browseResponse, pollingJob, runSummary } from './responses.mjs';

test('an older tab explains a stale decision and shows the updated application', async ({ page, context }) => {
  let submitted = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await context.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await context.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse(submitted ? [] : [job]) }));
  await context.route(`**/api/jobs/${job.id}`, route => route.fulfill({
    json: { ...job, status: submitted ? 'Submitted' : job.status },
  }));
  await context.route(`**/api/jobs/${job.id}/application`, route => {
    submitted = true;
    return route.fulfill({ json: { status: 'Submitted' } });
  });
  await context.route(`**/api/jobs/${job.id}/skip`, route => {
    expect(submitted).toBe(true);
    return route.fulfill({ status: 409, json: { detail: 'This job has changed. Review the latest version and try again.' } });
  });

  await page.goto('/');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Skip this role?' });
  await expect(dialog).toBeVisible();

  const secondTab = await context.newPage();
  await secondTab.goto('/');
  await secondTab.getByRole('button', { name: 'Mark applied' }).click();
  await expect(secondTab.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
  await dialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'This job has changed' })).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
});
