import { expect, test } from '@playwright/test';

test('opens the schedule from search runs and saves with a keyboard on mobile', { tag: '@mobile' }, async ({ page }) => {
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { times: [] } });
    const schedule = route.request().postDataJSON();
    expect(schedule).toEqual({ times: ['09:00', '17:30'], timezone: 'Europe/Lisbon' });
    return route.fulfill({ json: schedule });
  });
  await page.goto('/?view=activity');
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

for (const [schedule, field, value] of [
  [{ mode: 'weekly', weekdays: [0, 2], times: ['09:00'] }, 'Time', '09:00'],
  [{ mode: 'interval', date: '2026-12-12', hours: 4, times: ['14:20'] }, 'First search time', '14:20'],
  [{ mode: 'once', date: '2026-12-12', times: ['18:00'] }, 'Time', '18:00'],
  [{ mode: 'cron', expression: '0 9 * * MON-FRI' }, 'Cron expression', '0 9 * * MON-FRI'],
]) {
  test(`loads the form for a saved ${schedule.mode} schedule`, async ({ page }) => {
    await page.route('**/api/schedule', route => route.fulfill({ json: schedule }));
    await page.goto('/?view=schedule');
    await expect(page.getByLabel(field, { exact: true })).toHaveValue(value);
  });
}
