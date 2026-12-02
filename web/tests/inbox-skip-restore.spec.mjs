import { expect, test } from '@playwright/test';
import { browseResponse, pollingJob, runSummary } from './responses.mjs';

test('skip and restore dialogs send the chosen reason and offer undo', async ({ page }) => {
  let skipped = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/browse?*', route => {
    const showingSkipped = new URL(route.request().url()).searchParams.get('queue') === 'skipped';
    const detail = skipped ? { ...job, status: 'Decided not to apply' } : job;
    return route.fulfill({ json: browseResponse(showingSkipped === skipped ? [detail] : []) });
  });
  await page.route(`**/api/jobs/${job.id}`, route => route.fulfill({
    json: { ...job, status: skipped ? 'Decided not to apply' : job.status },
  }));
  await page.route(`**/api/jobs/${job.id}/skip`, route => {
    expect(route.request().postDataJSON()).toMatchObject({ version: job.version, reason: 'not-remote' });
    skipped = true;
    return route.fulfill({ json: { decision_id: 1 } });
  });
  await page.route(`**/api/jobs/${job.id}/restore`, route => {
    expect(route.request().postDataJSON()).toMatchObject({ version: job.version, reason: 'changed-mind' });
    skipped = false;
    return route.fulfill({ json: { decision_id: 2 } });
  });
  await page.route(`**/api/jobs/${job.id}/undo`, route => {
    expect(route.request().postDataJSON()).toEqual({ version: job.version, decision_id: 2 });
    skipped = true;
    return route.fulfill({ json: { undone: true } });
  });
  await page.goto('/');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await card.click();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const skip = detail.getByRole('button', { name: 'Skip', exact: true });
  const dialog = page.getByRole('dialog', { name: 'Skip this role?' });
  await skip.click();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(card).toBeVisible();
  await detail.getByRole('combobox', { name: 'Job status' }).selectOption('Decided not to apply');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await skip.click();
  await dialog.getByRole('combobox', { name: 'Reason' }).selectOption({ label: 'Job is not remote' });
  await dialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(page.getByRole('button', { name: 'Undo', exact: true })).toBeVisible();

  await page.getByRole('link', { name: 'Skipped', exact: true }).click();
  await card.click();
  await detail.getByRole('button', { name: 'Restore with reason' }).click();
  const restore = page.getByRole('dialog', { name: 'Restore this role?' });
  await restore.getByRole('combobox', { name: 'Reason' }).selectOption('changed-mind');
  await restore.getByRole('button', { name: 'Restore to inbox' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Restored to Job inbox.' })).toBeVisible();
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Decision undone.' })).toBeVisible();
});

test('restores a screened job in one click and shows its original evidence', async ({ page }) => {
  let restored = false;
  const evidence = [{ quote: 'Build billing and account settings', fact_ids: [] }];
  const screening = { outcome: 'excluded', reason: 'The work is outside the target.', evidence };
  const screened = { ...pollingJob, ...screening, screened_out: true };
  const inReview = { ...pollingJob, outcome: 'plausible', restored_screening: {
    ...screening, restored_from: 'screened_out',
  } };
  await page.route('**/api/jobs/browse?*', route => {
    const viewingScreened = new URL(route.request().url()).searchParams.get('queue') === 'screened_out';
    const jobs = viewingScreened ? (restored ? [] : [screened]) : (restored ? [inReview] : []);
    return route.fulfill({ json: browseResponse(jobs) });
  });
  await page.route(`**/api/jobs/${screened.id}/restore`, route => {
    expect(route.request().postDataJSON()).toMatchObject({ version: screened.version, reason: '' });
    restored = true;
    return route.fulfill({ json: { decision_id: 1 } });
  });
  await page.goto('/?queue=screened_out');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByText(evidence[0].quote, { exact: true })).toBeVisible();
  await detail.getByRole('button', { name: 'Restore to inbox', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Restored to Job inbox.' })).toBeVisible();
  await page.getByRole('link', { name: 'Job inbox', exact: true }).click();
  await detail.getByText('Original screening before restore').click();
  await expect(detail.getByText(evidence[0].quote, { exact: true })).toBeVisible();
});

test('screening feedback displays the reason and evidence', async ({ page }) => {
  const evidence = { reason: 'The posting requires local attendance.', evidence: [{ quote: 'Three days in the office.' }] };
  await page.route('**/api/screening-feedback', route => route.fulfill({ json: { entries: [
    { id: 1, title: 'Data Engineer', company: 'Example', action: 'skip', source: 'review', reason: 'not-remote', evidence },
  ] } }));
  await page.goto('/?queue=skipped');
  await page.getByRole('link', { name: 'Screening feedback' }).click();
  await expect(page.getByText('Skipped · Job is not remote')).toBeVisible();
  await expect(page.getByText(`Decision evidence: ${evidence.reason}`)).toBeVisible();
  await expect(page.getByText('Three days in the office.')).toBeVisible();
});
