import { expect, test } from '@playwright/test';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('pilot protects private pages and APIs before any browser session', async ({ request }) => {
  const home = await request.get('/', { maxRedirects: 0 });
  expect(home.status()).toBe(307);
  expect(new URL(home.headers().location, home.url()).pathname).toBe('/sign-in');
  expect(home.headers()['cache-control']).toContain('no-store');

  const profile = await request.get('/api/profile', {
    headers: { Authorization: 'Bearer untrusted', 'x-workos-session': 'untrusted', 'x-workos-middleware': 'true' },
  });
  expect(profile.status()).toBe(401);
  expect(profile.headers()['cache-control']).toContain('no-store');
  const logout = await request.post('/', { headers: { Origin: 'https://other.example' } });
  expect(logout.status()).toBe(403);
});

test('the invite sign-in and bad callback screens fit mobile Chrome', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Continue to sign in' })).toHaveAttribute('href', '/auth/start');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.goto('/auth/callback?code=untrusted&state=untrusted');
  await expect(page.getByRole('alert').filter({ hasText: 'couldn’t sign you in' })).toBeVisible();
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
