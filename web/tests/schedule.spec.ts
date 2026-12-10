import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';

test(
  'opens the schedule from search runs and saves with a keyboard on mobile',
  { tag: '@mobile' },
  async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 740 });
    const saving = Promise.withResolvers<void>();
    await page.route('**/api/schedule', async (route) => {
      if (route.request().method() === 'GET')
        return route.fulfill({ json: { mode: 'daily', times: [], timezone: null } });
      const schedule = route.request().postDataJSON();
      expect(schedule).toEqual({
        mode: 'daily',
        times: ['09:00', '17:30'],
        timezone: 'Europe/Lisbon',
      });
      await saving.promise;
      return route.fulfill({ json: schedule });
    });
    await page.route('**/api/jobs/metadata?scope=queues&*', (route) =>
      route.fulfill({
        json: { totals: { review: 2, applications: 1, skipped: 0, screened_out: 0 } },
      }),
    );
    await page.goto('/runs');
    const menu = page.getByRole('button', { name: 'Menu', exact: true });
    const drawer = page.getByRole('dialog', { name: 'Menu', exact: true });
    const searchRuns = drawer.getByRole('link', { name: 'Search runs', exact: true });
    const inbox = drawer.getByRole('link', { name: /^Job inbox/ });
    await menu.press('Enter');
    await expect(inbox).toHaveAccessibleName('Job inbox 2');
    await expect(drawer.getByRole('link', { name: /^Skipped/ })).toHaveText('Skipped');
    await expect(searchRuns).toHaveAttribute('aria-current', 'page');
    await page.keyboard.press('Escape');
    await expect(drawer).toBeHidden();
    await expect(menu).toBeFocused();
    await menu.press('Enter');
    await inbox.press('Enter');
    await expect(drawer).toBeHidden();
    await menu.press('Enter');
    await expect(inbox).toHaveAttribute('aria-current', 'page');
    await page.goBack();
    await expect(drawer).toBeHidden();
    await expect(menu).toBeFocused();
    await page.getByRole('link', { name: 'Manage schedule' }).click();
    const tabs = page.getByRole('navigation', { name: 'Settings' });
    await expect(tabs.getByRole('link', { name: 'Schedule' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    await chooseOption(page.getByRole('combobox', { name: 'Frequency' }), 'Daily');
    const zone = page.getByLabel(/^Time zone:/);
    const zoneSearch = page.getByRole('searchbox', { name: 'Search time zones' });
    const zoneResults = page.getByRole('group', { name: 'Time zones' });
    await zone.press('Enter');
    await expect(zoneSearch).toBeFocused();
    expect(await zoneResults.evaluate((list) => list.clientHeight)).toBeLessThanOrEqual(220);
    expect(await zoneResults.evaluate((list) => list.scrollHeight > list.clientHeight)).toBe(true);
    await zoneSearch.press('Tab');
    await expect(page.getByLabel('Time 1', { exact: true })).toBeFocused();
    await expect(zoneSearch).toBeHidden();
    await zone.press('Enter');
    await expect(zoneSearch).toBeFocused();
    await zoneSearch.fill('Lisbon');
    await zoneSearch.press('ArrowDown');
    await expect(zoneResults.getByRole('button', { name: 'Europe/Lisbon' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(zone).toHaveText('Europe/Lisbon');
    await page.getByLabel('Time 1', { exact: true }).fill('09:00');
    await page.getByRole('button', { name: 'Add time' }).click();
    await page.getByLabel('Time 2', { exact: true }).fill('17:30');
    await page.getByRole('button', { name: 'Save schedule' }).press('Enter');
    try {
      const remove = page.getByRole('button', { name: 'Remove time 2' });
      await expect(remove).toBeDisabled();
      await expect(remove).toHaveCSS('opacity', '1');
    } finally {
      saving.resolve();
    }
    await expect(page.getByText('Scheduled daily at 09:00, 17:30.')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
      true,
    );
  },
);

test('loads a saved weekly schedule with the standard frequency options', async ({ page }) => {
  const schedule = { mode: 'weekly', weekdays: [0, 2], times: ['09:00'], timezone: 'UTC' };
  await page.route('**/api/schedule', (route) => route.fulfill({ json: schedule }));
  await page.goto('/settings/schedule');
  await expect(page.getByLabel('Time', { exact: true })).toHaveValue('09:00');
  await expect(page.getByLabel('Monday')).toBeChecked();
  await page.getByRole('combobox', { name: 'Frequency' }).click();
  await expect(page.getByRole('listbox').getByRole('option')).toHaveText([
    'Paused',
    'Daily',
    'Weekly',
  ]);
});

test('saves a weekly schedule with one time and needs a weekday', async ({ page }) => {
  const saved: unknown[] = [];
  await page.route('**/api/schedule', (route) => {
    if (route.request().method() === 'GET')
      return route.fulfill({
        json: { mode: 'weekly', weekdays: [0], times: ['09:00'], timezone: 'UTC' },
      });
    saved.push(route.request().postDataJSON());
    return route.fulfill({ json: saved[0] });
  });
  await page.goto('/settings/schedule');
  const save = page.getByRole('button', { name: 'Save schedule' });
  await page.getByLabel('Monday').uncheck();
  await expect(save).toBeDisabled();
  await page.getByLabel('Wednesday').check();
  await save.click();
  await expect(page.getByText('Schedule saved.')).toBeVisible();
  expect(saved).toEqual([{ mode: 'weekly', times: ['09:00'], weekdays: [2], timezone: 'UTC' }]);
});
