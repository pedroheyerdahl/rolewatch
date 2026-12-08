import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import { mockLatestRun, mockBrowse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

test('refreshes beta eligibility on focus, navigation, and during a deferred search', async ({
  page,
}) => {
  let phase: 'idle' | 'deferred' | 'ready' = 'idle';
  let reads = 0;
  await page.clock.install();
  await mockLatestRun(page, () => {
    reads++;
    return {
      ...runSummary(false),
      search_in_progress: phase === 'deferred',
      full_search_completed: phase === 'ready',
    };
  });
  const nextStatus = () => page.waitForResponse('**/api/runs/latest');
  const initial = nextStatus();
  await page.goto('/settings');
  await (await initial).finished();
  await page.clock.fastForward(31_000);
  await page.clock.fastForward(31_000);
  expect(reads).toBe(1);

  const focused = nextStatus();
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await (await focused).finished();

  phase = 'deferred';
  await page.getByRole('link', { name: 'Search preferences', exact: true }).click();
  await expect.poll(() => reads).toBe(3);
  const banner = page.getByRole('complementary', { name: 'Public beta' });
  await expect(banner).toHaveCount(0);
  phase = 'ready';
  await page.clock.fastForward(31_000);
  await page.clock.fastForward(31_000);
  await expect(banner).toBeVisible();
});

test('the inbox takes over feedback after dismissal and keeps a collapsed draft', async ({
  page,
}) => {
  await mockLatestRun(page, () => ({ ...runSummary(false), full_search_completed: true }));
  const banner = page.getByRole('complementary', { name: 'Public beta' });
  await page.goto('/inbox');
  await expect(page.locator('.beta-feedback-inbox')).toHaveCount(0);
  await banner.getByRole('button', { name: 'Dismiss beta notice' }).click();
  const trigger = page.getByRole('main').getByRole('button', { name: 'Send feedback' });
  await trigger.click();
  const draft = page.getByRole('textbox', { name: 'What went wrong, or what could work better?' });
  await expect(draft).toBeFocused();
  await draft.fill('The job list stopped updating.');
  await trigger.click();
  await expect(draft).toBeHidden();
  await trigger.click();
  await expect(draft).toHaveValue('The job list stopped updating.');
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(trigger).toBeFocused();
  await trigger.click();
  await expect(draft).toHaveValue('');
  await page.reload();
  await expect(trigger).toBeVisible();
});

test('suggestion failures are alerts beside the suggestion action', async ({ page }) => {
  await page.route('**/api/profile/work-suggestions', (route) =>
    route.fulfill({ status: 503, json: { detail: 'Suggestions unavailable' } }),
  );
  await page.goto('/settings/search-preferences');
  const section = page.getByRole('button', { name: 'Suggest search targets' }).locator('..');
  await section.getByRole('button', { name: 'Suggest search targets' }).click();
  await expect(section.getByRole('alert')).toHaveText('Suggestions unavailable');
  await expect(section.getByRole('alert')).toHaveClass(/\berror\b/);
});

test('schedule feedback follows save and clears when the form changes', async ({ page }) => {
  let fail = true;
  await page.route('**/api/schedule', (route) => {
    if (route.request().method() === 'GET')
      return route.fulfill({ json: { mode: 'daily', times: [], timezone: null } });
    return fail
      ? route.fulfill({ status: 422, json: { detail: 'Invalid schedule' } })
      : route.fulfill({ json: route.request().postDataJSON() });
  });
  await page.goto('/settings/schedule');
  const form = page.locator('.schedule form');
  await form.getByRole('button', { name: 'Save schedule' }).click();
  await expect(form.getByRole('alert')).toHaveText('Invalid schedule');
  await chooseOption(page.getByRole('combobox', { name: 'Frequency' }), 'Daily');
  await expect(form.getByRole('alert')).toHaveCount(0);
  fail = false;
  await form.getByRole('button', { name: 'Save schedule' }).click();
  await expect(form.getByRole('status')).toHaveText('Schedule saved.');
  await chooseOption(page.getByRole('combobox', { name: 'Frequency' }), 'Paused');
  await expect(form.getByRole('status')).toHaveCount(0);
});

test('company failures appear in the section that failed', async ({ page }) => {
  await page.route('**/api/companies/watch', (route) =>
    route.fulfill({ status: 422, json: { detail: 'Watch failed' } }),
  );
  await page.route('**/api/companies/block', (route) =>
    route.fulfill({ status: 422, json: { detail: 'Block failed' } }),
  );
  await page.goto('/settings/search-preferences');
  const watch = page.getByRole('region', { name: 'Companies to watch' });
  const block = page.getByRole('region', { name: 'Companies to avoid' });
  await watch.getByLabel('Company name').fill('Example');
  await watch.getByLabel('Careers or job URL').fill('https://example.com');
  await watch.getByRole('button', { name: 'Watch company' }).click();
  await expect(watch.getByRole('alert')).toHaveText('Watch failed');
  await block.getByLabel('Company to avoid').fill('Example');
  await block.getByRole('button', { name: 'Avoid company' }).click();
  await expect(block.getByRole('alert')).toHaveText('Block failed');
});

test('duplicate profile skills show feedback beside the relevant input', async ({ page }) => {
  await page.route('**/api/profile', async (route) => {
    const response = await route.fetch();
    const profile = await response.json();
    return route.fulfill({
      json: {
        ...profile,
        facts: [{ id: 'skill-test', text: 'Skill: Python' }],
        missing_skills: ['COBOL'],
      },
    });
  });
  await page.goto('/settings');
  const skill = page.getByLabel('Add a skill', { exact: true });
  await skill.fill('Python');
  await page.getByRole('button', { name: 'Add skill', exact: true }).click();
  await expect(skill.locator('xpath=ancestor::form').getByRole('alert')).toContainText('already');
  const missing = page.getByLabel('Add a missing skill');
  await missing.fill('COBOL');
  await page.getByRole('button', { name: 'Add missing skill' }).click();
  await expect(missing.locator('xpath=ancestor::form').getByRole('alert')).toContainText('already');
});

test('failed job actions show the error in job details without a misleading refresh', async ({
  page,
}) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await mockLatestRun(page, () => runSummary(false));
  await mockBrowse(page, () => [pollingJob]);
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: pollingJob }));
  await page.route(`**/api/jobs/${pollingJob.id}/skip`, (route) =>
    route.fulfill({ status: 503, json: { detail: 'Skip failed' } }),
  );
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Skip role' }).click();
  await expect(detail.getByRole('alert')).toHaveText('Skip failed');
  await expect(detail.getByRole('button', { name: 'Refresh' })).toHaveCount(0);
});

test('feedback history can recover after a load failure', async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: 'rolewatch-locale', value: 'es', url: baseURL! }]);
  let unavailable = true;
  await page.route('**/api/screening-feedback', (route) =>
    unavailable
      ? route.fulfill({ status: 503, json: { detail: 'Rolewatch API is unavailable' } })
      : route.fulfill({ json: { entries: [] } }),
  );
  await page.goto('/feedback');
  const alert = page
    .getByRole('alert')
    .filter({ hasText: 'La API de Rolewatch no está disponible' });
  await expect(alert).toBeVisible();
  await expect(alert).toHaveClass(/\berror\b/);
  unavailable = false;
  await alert.getByRole('button', { name: 'Reintentar' }).click();
  await expect(page.getByText('Aún no hay motivos.', { exact: false })).toBeVisible();
});

test('company removal failures appear by the affected row', async ({ page }) => {
  await page.route('**/api/companies', (route) =>
    route.fulfill({
      json: {
        watched: [{ id: 'example', name: 'Watched Example', url: 'https://example.com' }],
        blocked: ['Blocked Example'],
      },
    }),
  );
  await page.route('**/api/sources/example', (route) =>
    route.fulfill({ status: 503, json: { detail: 'Remove failed' } }),
  );
  await page.route('**/api/companies/block', (route) =>
    route.fulfill({ status: 503, json: { detail: 'Unblock failed' } }),
  );
  await page.goto('/settings/search-preferences');
  const watched = page
    .getByRole('button', { name: 'Stop watching Watched Example' })
    .locator('xpath=ancestor::li');
  await watched.getByRole('button').click();
  await expect(watched.getByRole('alert')).toHaveText('Remove failed');
  const blocked = page
    .getByRole('button', { name: 'Stop avoiding Blocked Example' })
    .locator('xpath=ancestor::li');
  await blocked.getByRole('button').click();
  await expect(blocked.getByRole('alert')).toHaveText('Unblock failed');
});
