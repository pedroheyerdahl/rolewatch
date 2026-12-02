import { expect, test } from '@playwright/test';

test('opens the schedule from search runs and saves with a keyboard on mobile', { tag: '@mobile' }, async ({ page }) => {
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { times: [] } });
    const schedule = route.request().postDataJSON();
    expect(schedule).toEqual({ times: ['09:00', '17:30'], timezone: 'Europe/Lisbon' });
    return route.fulfill({ json: schedule });
  });
  await page.goto('/');
  const searchRuns = page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Search runs', exact: true });
  await searchRuns.click();
  await expect(searchRuns).toHaveAttribute('aria-current', 'page');
  await page.getByRole('link', { name: 'Manage schedule' }).click();
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link', { name: 'Schedule' })).toHaveAttribute('aria-current', 'page');
  await page.getByLabel('Frequency').selectOption('daily');
  await page.getByLabel('Time zone').selectOption('Europe/Lisbon');
  await page.getByLabel('Time 1', { exact: true }).fill('09:00');
  await page.getByRole('button', { name: 'Add time' }).click();
  await page.getByLabel('Time 2', { exact: true }).fill('17:30');
  await page.getByRole('button', { name: 'Save schedule' }).press('Enter');
  await expect(page.getByText('Scheduled daily at 09:00, 17:30.')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('loads a saved weekly schedule with the standard frequency options', async ({ page }) => {
  const schedule = { mode: 'weekly', weekdays: [0, 2], times: ['09:00'] };
  await page.route('**/api/schedule', route => route.fulfill({ json: schedule }));
  await page.goto('/?view=schedule');
  await expect(page.getByLabel('Time', { exact: true })).toHaveValue('09:00');
  await expect(page.getByLabel('Monday')).toBeChecked();
  await expect(page.getByLabel('Frequency').locator('option')).toHaveText(['Paused', 'Daily', 'Weekly']);
});

for (const [schedule, summary] of [
  [{ mode: 'interval', date: '2026-12-12', hours: 4, times: ['14:20'] }, 'Searches every 4 hours'],
  [{ mode: 'once', date: '2026-12-12', times: ['18:00'] }, 'One-time search'],
  [{ mode: 'cron', expression: '0 9 * * MON-FRI' }, 'Cron schedule enabled.'],
]) {
  test(`keeps a saved ${schedule.mode} schedule until it is replaced`, async ({ page }) => {
    await page.route('**/api/schedule', async route => {
      if (route.request().method() === 'GET') return route.fulfill({ json: schedule });
      const settings = route.request().postDataJSON();
      expect(settings).toEqual({ times: [], timezone: 'UTC' });
      return route.fulfill({ json: settings });
    });
    await page.goto('/?view=schedule');
    await expect(page.getByText(summary, { exact: false })).toBeVisible();
    await expect(page.getByLabel('Frequency')).toHaveValue('saved');
    await expect(page.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
    await page.getByLabel('Frequency').selectOption('paused');
    await page.getByLabel('Time zone').selectOption('UTC');
    await page.getByRole('button', { name: 'Save schedule' }).click();
    await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
  });
}
