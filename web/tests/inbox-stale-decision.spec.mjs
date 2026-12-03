import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

test('an older tab explains a stale decision and shows the updated application', async ({
  page,
  context,
}) => {
  let submitted = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await context.route('**/api/runs/latest*', (route) => route.fulfill({ json: runSummary(false) }));
  await context.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await context.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse(submitted ? [] : [job]) }),
  );
  await context.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill({
      json: { ...job, status: submitted ? 'Submitted' : job.status },
    }),
  );
  await context.route(`**/api/jobs/${job.id}/application`, (route) => {
    submitted = true;
    return route.fulfill({ json: { status: 'Submitted' } });
  });
  await context.route(`**/api/jobs/${job.id}/skip`, (route) => {
    expect(submitted).toBe(true);
    return route.fulfill({
      status: 409,
      json: { detail: 'This job has changed. Review the latest version and try again.' },
    });
  });

  await page.goto('/app');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Skip this role?' });

  const secondTab = await context.newPage();
  await secondTab.goto('/app');
  const applied = secondTab.waitForResponse(`**/api/jobs/${job.id}/application`);
  await secondTab.getByRole('button', { name: 'Mark applied' }).click();
  await applied;
  await dialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'This job has changed' })).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
});

test('an imported application status stays visible until it is updated', async ({ page }) => {
  let status = 'Incomplete';
  const job = { ...pollingJob, outcome: 'plausible' };
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await page.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse([{ ...job, status }]) }),
  );
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: { ...job, status } }));
  await page.route(`**/api/jobs/${job.id}/application`, (route) => {
    expect(route.request().postDataJSON()).toEqual({
      status: 'Submitted',
      expected_status: 'Incomplete',
    });
    status = 'Submitted';
    return route.fulfill({ json: { status } });
  });

  await page.goto('/app?view=applications');
  const select = page.getByRole('combobox', { name: 'Job status' });
  await expect(select).toHaveValue('Incomplete');
  await expect(select.locator('option', { hasText: 'Incomplete' })).toBeDisabled();
  await expect(select.locator('option', { hasText: 'Unknown' })).toHaveCount(0);
  await select.selectOption('Submitted');
  await expect(select).toHaveValue('Submitted');
  await expect(select.locator('option', { hasText: 'Incomplete' })).toHaveCount(0);
});
