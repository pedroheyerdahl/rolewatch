import { expect, test } from '@playwright/test';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('pilot protects private pages and APIs before any browser session', async ({ request }) => {
  const home = await request.get('/?view=profile', { maxRedirects: 0 });
  expect(home.status()).toBe(307);
  expect(new URL(home.headers().location, home.url()).pathname).toBe('/sign-in');
  expect(home.headers()['cache-control']).toContain('no-store');

  const admin = await request.get('/admin', { maxRedirects: 0 });
  expect(admin.status()).toBe(307);
  expect(new URL(admin.headers().location, admin.url()).pathname).toBe('/sign-in');

  for (const path of ['/api/profile', '/api/session/access', '/api/admin/workspaces']) {
    const response = await request.get(path, {
      headers: { Authorization: 'Bearer untrusted', 'x-workos-session': 'untrusted', 'x-workos-middleware': 'true' },
    });
    expect(response.status()).toBe(401);
    expect(response.headers()['cache-control']).toContain('no-store');
  }
  const logout = await request.post('/', { headers: { Origin: 'https://other.example' } });
  expect(logout.status()).toBe(403);
});

test('the invite sign-in and bad callback screens fit mobile Chrome', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveURL(/\/welcome$/);
  await expect(page.getByRole('heading', { name: 'Job hunt far beyond the usual boards. Your best matches, all in one inbox.' })).toBeVisible();
  await expect(page.getByText('Example AI match', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Find my matches' }).click();
  await expect(page.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute('href', '/auth/start');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const centerOffset = await page.getByRole('main').evaluate(main => {
    const { top, bottom } = main.getBoundingClientRect();
    const headerBottom = document.querySelector('header').getBoundingClientRect().bottom;
    return Math.abs((top + bottom) / 2 - (headerBottom + innerHeight) / 2);
  });
  expect(centerOffset, 'sign-in content is centered below the header').toBeLessThanOrEqual(2);
  await page.goto('/auth/callback?code=untrusted&state=untrusted');
  await expect(page.getByRole('alert').filter({ hasText: 'couldn’t sign you in' })).toBeVisible();
  await page.goto('/sign-in?problem=invite');
  await expect(page.getByRole('main').getByRole('alert')).toContainText('Use the Google account that received your Rolewatch invitation.');
});

test('Railway returns 503 when WorkOS is disabled', async ({ request }) => {
  test.skip(!unconfiguredOrigin, 'Requires the unconfigured Railway fixture');

  await expect(async () => {
    for (const path of ['/', '/api/health']) {
      const response = await request.get(unconfiguredOrigin + path, { maxRedirects: 0 });
      expect(response.status()).toBe(503);
      expect(response.headers()['cache-control']).toContain('no-store');
    }
  }).toPass({ timeout: 10_000 });
});
