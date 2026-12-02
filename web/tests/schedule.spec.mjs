import { expect, test } from '@playwright/test';

async function mockSchedule(page, date) {
  let schedule = { times: [] };
  await page.route('**/api/schedule', route => {
    if (route.request().method() === 'PUT') schedule = route.request().postDataJSON();
    const next_run = schedule.mode === 'cron' ? `${date}T09:00:00-03:00` : undefined;
    return route.fulfill({ json: { ...schedule, next_run } });
  });
}

const futureDate = () => new Date(Date.now() + 2 * 864e5).toISOString().slice(0, 10);

test('opens the schedule from search runs and saves with a keyboard on mobile', { tag: '@mobile' }, async ({ page }) => {
  await mockSchedule(page, futureDate());
  await page.goto('/?view=activity');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  await expect(page.getByRole('heading', { name: 'Search runs' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Job inbox' })).toBeVisible();
  await expect(nav.getByText('Work', { exact: true })).toHaveCount(0);
  await expect(nav.getByRole('group', { name: 'Insights' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save schedule' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Manage schedule' }).click();
  await expect(page).toHaveURL(/view=schedule/);
  await expect(page.getByRole('heading', { level: 1, name: 'Schedule' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Settings', exact: true })).toHaveAttribute('aria-current', 'page');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link', { name: 'Schedule' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
  const frequency = page.getByLabel('Frequency');
  const save = page.getByRole('button', { name: 'Save schedule' });
  await frequency.selectOption('daily');
  await page.getByLabel('Time 1', { exact: true }).fill('09:00');
  await page.getByRole('button', { name: 'Add time' }).click();
  await page.getByLabel('Time 2', { exact: true }).fill('17:30');
  await save.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByText('Scheduled daily at 09:00, 17:30.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('shows a saved weekly and interval schedule', async ({ page }) => {
  const date = futureDate();
  await mockSchedule(page, date);
  await page.goto('/?view=schedule');
  const frequency = page.getByLabel('Frequency');
  const save = page.getByRole('button', { name: 'Save schedule' });
  await frequency.selectOption('weekly');
  await page.getByRole('checkbox', { name: 'Monday' }).check();
  await page.getByRole('checkbox', { name: 'Wednesday' }).check();
  await save.click();
  await expect(page.getByText('Searches on Monday, Wednesday at 09:00.')).toBeVisible();
  await frequency.selectOption('interval');
  await page.getByLabel('Hours between searches').fill('4');
  await page.getByLabel('First search date').fill(date);
  await page.getByLabel('First search time').fill('14:20');
  await save.click();
  await expect(page.getByText(`Searches every 4 hours starting on ${date} at 14:20.`)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('First search time')).toHaveValue('14:20');
});

test('shows a one-time search, the next cron run, and a paused schedule', async ({ page }) => {
  const date = futureDate();
  await mockSchedule(page, date);
  await page.goto('/?view=schedule');
  const frequency = page.getByLabel('Frequency');
  const save = page.getByRole('button', { name: 'Save schedule' });
  await frequency.selectOption('once');
  await page.getByLabel('Date', { exact: true }).fill(date);
  await page.getByLabel('Time', { exact: true }).fill('18:00');
  await save.click();
  await expect(page.getByText(`One-time search on ${date} at 18:00.`)).toBeVisible();
  await frequency.selectOption('cron');
  await page.getByLabel('Cron expression').fill('0 9 * * MON-FRI');
  await save.click();
  await expect(page.getByText(/Next scheduled search.*9:00 AM/)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Cron expression')).toHaveValue('0 9 * * MON-FRI');
  await frequency.selectOption('paused');
  await save.click();
  await expect(page.getByText('Scheduled searches are paused.')).toBeVisible();
});
