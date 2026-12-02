import { expect, test } from '@playwright/test';

test('opens the schedule from search runs and saves with a keyboard on mobile', { tag: '@mobile' }, async ({ page }) => {
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { mode: 'daily', times: [], timezone: null } });
    const schedule = route.request().postDataJSON();
    expect(schedule).toEqual({ mode: 'daily', times: ['09:00', '17:30'], timezone: 'Europe/Lisbon' });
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
  const schedule = { mode: 'weekly', weekdays: [0, 2], times: ['09:00'], timezone: 'UTC' };
  await page.route('**/api/schedule', route => route.fulfill({ json: schedule }));
  await page.goto('/?view=schedule');
  await expect(page.getByLabel('Time', { exact: true })).toHaveValue('09:00');
  await expect(page.getByLabel('Monday')).toBeChecked();
  await expect(page.getByLabel('Frequency').locator('option')).toHaveText(['Paused', 'Daily', 'Weekly']);
});
