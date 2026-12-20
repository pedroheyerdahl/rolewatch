import { expect, test } from '@playwright/test';
import { guidePaths, signIn } from './pilot';

test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('signed-out visitors can retry feedback from Contact and admins receive it once', async ({
  page,
}) => {
  const message = `The remote jobs guide could explain <strong>international applicants</strong>. ${Date.now()}`;
  await page.goto(guidePaths.en);
  await expect(page.getByRole('complementary', { name: 'Beta', exact: true })).toHaveCount(0);
  await page.goto('/contact');
  const feedback = page.getByRole('region', { name: 'Bugs and feedback' });
  await feedback.getByRole('button', { name: 'Send feedback' }).click();
  await feedback.getByRole('textbox').fill(message);
  await page.route(
    '**/contact',
    async (route) => {
      await route.fetch();
      await route.abort();
    },
    { times: 1 },
  );
  await feedback.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(feedback.getByRole('alert')).toContainText('Try again.');
  await feedback.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(feedback.getByRole('status')).toHaveText('Thanks, we got your feedback.');
  await expect(page).toHaveURL('/contact');
  expect((await page.request.get('/api/admin/product-feedback')).status()).toBe(401);

  await signIn(page);
  await page.goto('/admin');
  const feedbackLink = page.getByRole('link', { name: /^User feedback [1-9]\d* new$/ });
  await expect(feedbackLink).toBeVisible();
  await expect(page.getByText(message, { exact: true })).toHaveCount(0);
  await feedbackLink.click();
  await expect(page).toHaveURL('/admin/feedback');
  await expect(page.getByText(message, { exact: true })).toHaveCount(1);
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Admin', exact: true })).toHaveAttribute(
    'aria-current',
    'page',
  );
  await page.keyboard.press('Escape');
  await page.getByRole('link', { name: 'Overview', exact: true }).click();
  await expect(page.getByRole('link', { name: 'User feedback 0', exact: true })).toBeVisible();
});

test('feedback distinguishes a failed refresh from an empty inbox', async ({ page }) => {
  await signIn(page);
  const now = Date.now();
  await page.clock.setFixedTime(now);
  let unavailable = false;
  await page.route('**/api/admin/product-feedback', (route) =>
    unavailable
      ? route.fulfill({ status: 503, json: {} })
      : route.fulfill({ json: { entries: [], next_before: null, new_count: 0 } }),
  );
  await page.goto('/admin');
  const emptyLink = page.getByRole('link', { name: 'User feedback 0', exact: true });
  await expect(emptyLink).toBeVisible();

  unavailable = true;
  await page.clock.setFixedTime(now + 60_000);
  await emptyLink.click();
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load product feedback.' });
  await expect(alert).toBeVisible();
  const emptyMessage = page.getByText('No messages yet.', { exact: true });
  await expect(emptyMessage).toHaveCount(0);

  await page.getByRole('link', { name: 'Overview', exact: true }).click();
  await expect(page).toHaveURL('/admin');
  const feedbackLink = page.getByRole('link', { name: /^User feedback/ });
  unavailable = false;
  await feedbackLink.click();
  await expect(emptyMessage).toBeVisible();
});

test('retrying a feedback refresh loads the latest messages', async ({ page }) => {
  await signIn(page);
  let latestMessage = 'Previously received';
  let failLatest = false;
  await page.route('**/api/admin/product-feedback/seen', (route) =>
    route.fulfill({ json: { new_count: 0 } }),
  );
  await page.route('**/api/admin/product-feedback*', async (route) => {
    const older = new URL(route.request().url()).searchParams.has('before');
    if (failLatest && !older) return route.fulfill({ status: 503, json: {} });
    const received_at = '2026-12-07T12:00:00Z';
    return route.fulfill({
      json: {
        entries: older
          ? [{ id: 1, message: 'Older feedback', received_at }]
          : Array.from({ length: 25 }, (_, index) => ({
              id: 26 - index,
              message: index === 0 ? latestMessage : `Feedback ${index}`,
              received_at,
            })),
        next_before: older ? null : 2,
        new_count: 26,
      },
    });
  });
  await page.goto('/admin');
  await page.getByRole('link', { name: 'User feedback 26 new', exact: true }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
  failLatest = true;
  await page.reload();
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load product feedback.' });
  await expect(alert).toBeVisible();
  failLatest = false;
  latestMessage = 'New feedback since the last refresh';
  await alert.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Older messages' }).click();
  await expect(page.getByText('Older feedback', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Newer messages' }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
});
