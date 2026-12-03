import { expect, test } from '@playwright/test';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('pilot protects private pages and APIs before any browser session', async ({ request }) => {
  for (const path of ['/app', '/app?view=profile']) {
    const workspace = await request.get(path, { maxRedirects: 0 });
    expect(workspace.status()).toBe(307);
    expect(new URL(workspace.headers().location, workspace.url()).pathname).toBe('/sign-in');
    expect(workspace.headers()['cache-control']).toContain('no-store');
  }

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
  const logout = await request.post('/app', { headers: { Origin: 'https://other.example' } });
  expect(logout.status()).toBe(403);

  const video = await request.get('/landing/light-desktop.mp4', { headers: { Range: 'bytes=0-31' }, maxRedirects: 0 });
  expect(video.status()).toBe(206);
  expect(video.headers()['content-type']).toBe('video/mp4');
});

test('the hosted landing, invite sign-in, and bad callback fit mobile Chrome', async ({ page, baseURL }) => {
  await page.goto('/');
  await expect(page).toHaveURL(new URL('/', baseURL).href);
  await expect(page.getByRole('heading', { name: 'Job hunt far beyond the usual boards. Your best matches, all in one inbox.' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'A deep search built around you' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute('href', '/sign-in');
  await expect(page.getByRole('link', { name: 'Sign up', exact: true })).toHaveCount(0);
  await page.getByRole('link', { name: 'Find my matches' }).first().click();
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

test('successful sign-in lands in the workspace', async ({ page, baseURL }) => {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  const startPath = await page.getByRole('link', { name: 'Continue with Google' }).getAttribute('href');
  const start = await page.request.get(startPath, { maxRedirects: 0 });
  expect(start.status()).toBe(307);
  const authorization = new URL(start.headers().location);
  const callback = new URL('/auth/callback', baseURL);
  expect(authorization.searchParams.get('redirect_uri')).toBe(callback.href);
  const state = authorization.searchParams.get('state');
  expect(state).toBeTruthy();
  callback.searchParams.set('state', state);
  callback.searchParams.set('code', 'browser-test-code');
  await page.goto(callback.href);
  await expect(page).toHaveURL(new URL('/app', baseURL).href);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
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
