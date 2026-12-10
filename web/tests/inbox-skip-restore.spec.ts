import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import {
  mockLatestRun,
  browseResponse,
  emptyMetadata,
  pollingJob,
  runSummary,
} from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
});

test('skip and restore dialogs send the chosen reason and offer undo', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.clock.install();
  const job = { ...pollingJob, outcome: 'plausible' };
  let skipped = false;
  let reason: string;
  const skipReasons = ['possible-duplicate', 'employer-location-mismatch'];
  const counts = Promise.withResolvers<void>();
  const browse = Promise.withResolvers<void>();
  await page.route('**/api/jobs/metadata?scope=queues&*', async (route) => {
    if (skipped) await counts.promise;
    await route.fulfill({
      json: { totals: { review: skipped ? 0 : 1, skipped: skipped ? 1 : 0 } },
    });
  });
  const currentJob = () => ({
    ...job,
    status: skipped ? 'Decided not to apply' : job.status,
    ...(skipped && { skip_reason: reason }),
  });
  const summary = runSummary(false);
  await mockLatestRun(page, () => ({
    ...summary,
    latest_search: { ...summary.latest_search, phase: 'paused' },
    onboarding: { brief_saved: true, has_evidence: true, search_completed: false, hidden: false },
  }));
  await page.route('**/api/jobs/browse?*', async (route) => {
    const viewingSkipped = new URL(route.request().url()).searchParams.get('queue') === 'skipped';
    if (skipped && !viewingSkipped) await browse.promise;
    return route.fulfill({
      json: browseResponse(viewingSkipped === skipped ? [currentJob()] : []),
    });
  });
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: currentJob() }));
  await page.route(`**/api/jobs/${job.id}/skip`, (route) => {
    const decision = route.request().postDataJSON();
    expect(decision).toMatchObject({
      version: job.version,
      reason: skipReasons.shift(),
    });
    reason = decision.reason;
    skipped = true;
    return route.fulfill({ json: { decision_id: skipReasons.length ? 1 : 2 } });
  });
  await page.route(`**/api/jobs/${job.id}/restore`, (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      version: job.version,
      reason: 'changed-mind',
    });
    skipped = false;
    return route.fulfill({ json: { decision_id: 3 } });
  });
  await page.route(`**/api/jobs/${job.id}/undo`, (route) => {
    const { decision_id } = route.request().postDataJSON();
    expect([1, 3]).toContain(decision_id);
    skipped = decision_id === 3;
    return route.fulfill({ json: { undone: true } });
  });
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const dialog = page.getByRole('dialog', { name: 'Skip this role?' });
  const skip = detail.getByRole('button', { name: 'Skip', exact: true });
  await skip.press('Enter');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(skip).toBeFocused();
  await skip.click();
  const reasonField = dialog.getByRole('combobox', { name: 'Reason' });
  await dialog.evaluate(async (element) => {
    await Promise.all(element.getAnimations().map((animation) => animation.finished));
  });
  await reasonField.press('Space');
  const reasonMenu = dialog.getByRole('listbox');
  await expect(reasonMenu).toBeVisible();
  expect((await reasonMenu.boundingBox())?.height).toBeGreaterThan(250);
  await page.keyboard.press('Escape');
  await expect(dialog.getByRole('listbox')).toBeHidden();
  await expect(reasonField).toBeFocused();
  await chooseOption(reasonField, 'Possible duplicate');
  const moved = page
    .getByRole('region', { name: 'Job inbox' })
    .getByRole('status')
    .filter({ hasText: 'Moved to Skipped.' });
  try {
    await dialog.getByRole('button', { name: 'Skip role' }).click();
    await expect(moved).toBeVisible();
    await expect(moved.getByRole('button', { name: 'Undo' })).toBeEnabled();
  } finally {
    browse.resolve();
    counts.resolve();
  }
  const undo = moved.getByRole('button', { name: 'Undo' });
  await expect(undo).toBeEnabled();
  await undo.focus();
  await page.clock.fastForward(10_000);
  await expect(undo).toBeFocused();
  await undo.click();
  await expect(detail.getByRole('heading', { name: 'Data Engineer' })).toBeVisible();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await chooseOption(
    dialog.getByRole('combobox', { name: 'Reason' }),
    'Employer outside preferred locations',
  );
  await dialog.getByRole('button', { name: 'Skip role' }).click();
  await expect(moved).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run search', exact: true })).toHaveCount(0);
  await page.getByRole('link', { name: 'View Search runs' }).focus();
  await page.clock.fastForward(10_000);
  await expect(moved).toHaveCount(0);

  await page.getByRole('link', { name: /^Skipped(?: \d+)?$/ }).click();
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await expect(
    card.getByText('Employer outside preferred locations', { exact: true }),
  ).toBeVisible();
  await expect(card.getByText('Skipped', { exact: true })).toHaveCount(0);
  await detail.getByRole('button', { name: 'Restore with reason' }).click();
  const restore = page.getByRole('dialog', { name: 'Restore this role?' });
  await chooseOption(restore.getByRole('combobox', { name: 'Reason' }), 'I changed my mind');
  await restore.getByRole('button', { name: 'Restore to inbox' }).click();
  await expect(
    page
      .getByRole('region', { name: 'Skipped' })
      .getByRole('status')
      .filter({ hasText: 'Restored to Job inbox.' }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Decision undone.' })).toBeVisible();
});

test('restores a screened job in one click and shows its original evidence', async ({ page }) => {
  await page.clock.install();
  const evidence = [{ quote: 'Build billing and account settings', fact_ids: [] }];
  const screening = { outcome: 'excluded', reason: 'The work is outside the target.', evidence };
  const screened = { ...pollingJob, ...screening, screened_out: true };
  const inReview = {
    ...pollingJob,
    outcome: 'plausible',
    restored_screening: {
      ...screening,
      restored_from: 'screened_out',
    },
  };
  let job: typeof screened | typeof inReview = screened;
  await page.route('**/api/jobs/browse?*', (route) => {
    const viewingScreened =
      new URL(route.request().url()).searchParams.get('queue') === 'screened_out';
    return route.fulfill({
      json: browseResponse(
        viewingScreened === ('screened_out' in job && job.screened_out) ? [job] : [],
      ),
    });
  });
  await page.route(`**/api/jobs/${screened.id}`, (route) => route.fulfill({ json: job }));
  await page.route(`**/api/jobs/${screened.id}/restore`, (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ version: screened.version, reason: '' });
    job = inReview;
    return route.fulfill({ json: { decision_id: 1 } });
  });
  await page.goto('/screened-out');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await detail.getByRole('button', { name: 'Restore to inbox', exact: true }).click();
  const restored = page.getByRole('status').filter({ hasText: 'Restored to Job inbox.' });
  await expect(restored).toBeVisible();
  await page.clock.fastForward(10_000);
  await expect(restored.getByRole('button', { name: 'Undo' })).toBeEnabled();
  await page.getByRole('link', { name: /^Job inbox/ }).click();
  await detail.getByText('Original screening before restore').click();
  await expect(detail.getByText(evidence[0].quote, { exact: true })).toBeVisible();
});

test('a job restored from Skipped says its availability and assessment are unknown', async ({
  page,
}) => {
  const restored = {
    ...pollingJob,
    has_live_source: false,
    has_current_assessment: false,
    restored_screening: { restored_from: 'skipped' },
  };
  await page.route('**/api/jobs/browse?*', (route) =>
    route.fulfill({ json: browseResponse([restored]) }),
  );
  await page.route(`**/api/jobs/${restored.id}`, (route) => route.fulfill({ json: restored }));
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(
    detail.getByText(
      'Restored from your history. The current availability of this posting is unconfirmed.',
    ),
  ).toBeVisible();
  await expect(detail.getByText('This posting has no saved assessment.')).toBeVisible();
  await expect(detail.getByText('Original screening before restore')).toHaveCount(0);
});

test('screening feedback displays the reason and evidence', async ({ page }) => {
  const evidence = {
    reason: 'The posting requires local attendance.',
    evidence: [{ quote: 'Three days in the office.' }],
  };
  await page.route('**/api/screening-feedback', (route) =>
    route.fulfill({
      json: {
        entries: [
          {
            id: 1,
            title: 'Data Engineer',
            company: 'Example',
            action: 'skip',
            source: 'review',
            reason: 'local-employer',
            evidence,
          },
        ],
      },
    }),
  );
  await page.goto('/skipped');
  await page.getByRole('link', { name: 'Screening feedback' }).click();
  await expect(page.getByText('Skipped · Employer is in my country')).toBeVisible();
  await page.getByText('Decision evidence', { exact: true }).click();
  await expect(page.getByText(evidence.reason)).toBeVisible();
  await expect(page.getByText('Three days in the office.')).toBeVisible();
});

test('job decision feedback and Undo stay in the queue that made the decision', async ({
  page,
}) => {
  let skipped = false;
  let showOtherJobs = true;
  const otherJobs = Array.from({ length: 9 }, (_, index) => ({
    ...pollingJob,
    id: `other-job-${index}`,
    title: `Other role ${index + 1}`,
  }));
  const currentJob = () => ({
    ...pollingJob,
    status: skipped ? 'Decided not to apply' : pollingJob.status,
    ...(skipped && { skip_reason: null }),
  });
  const restoreStarted = Promise.withResolvers<void>();
  const releaseRestore = Promise.withResolvers<void>();
  await mockLatestRun(page, () => runSummary(false));
  await page.route('**/api/jobs/browse?*', (route) => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const visibleJobs = skipped === (queue === 'skipped') ? [currentJob()] : [];
    return route.fulfill({
      json: browseResponse(
        queue === 'review' && showOtherJobs ? [...otherJobs, ...visibleJobs] : visibleJobs,
      ),
    });
  });
  await page.route('**/api/jobs/other-job-*', (route) => route.fulfill({ json: otherJobs[0] }));
  await page.route(`**/api/jobs/${pollingJob.id}/*`, async (route) => {
    const action = new URL(route.request().url()).pathname.split('/').at(-1);
    if (action === 'restore') {
      restoreStarted.resolve();
      await releaseRestore.promise;
    }
    skipped = action === 'skip';
    return route.fulfill({ json: { decision_id: 1 } });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) =>
    route.fulfill({ json: currentJob() }),
  );
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.goto('/inbox');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const moved = page.getByRole('status').filter({ hasText: 'Moved to Skipped.' });
  await page.getByRole('button', { name: /Data Engineer/ }).click();
  await page.getByRole('button', { name: 'Skip', exact: true }).click();
  await page.getByRole('button', { name: 'Skip role', exact: true }).click();
  const undo = page.getByRole('button', { name: 'Undo', exact: true });
  await expect(undo).toBeInViewport();
  showOtherJobs = false;
  await nav.getByRole('link', { name: 'Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Profile', exact: true })).toBeVisible();
  await expect(moved).toHaveCount(0);
  await expect(undo).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(undo).toHaveCount(0);
  await nav.getByRole('link', { name: 'Skipped' }).click();
  const job = page.getByRole('button', { name: /Data Engineer/ });
  await expect(job).toContainText('No reason given');
  await expect(moved).toHaveCount(0);

  await page.getByRole('button', { name: 'Restore to inbox', exact: true }).click();
  await restoreStarted.promise;
  try {
    await nav.getByRole('link', { name: 'Job inbox' }).click();
    await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  } finally {
    releaseRestore.resolve();
  }
  await expect(job).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: 'Restored to Job inbox.' })).toHaveCount(
    0,
  );
  await expect(undo).toHaveCount(0);
});
