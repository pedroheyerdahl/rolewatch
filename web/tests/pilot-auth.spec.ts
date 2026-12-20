import { expect, test } from '@playwright/test';
import { fillSignupDetails, signIn, submitSignupPasswords } from './pilot';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('pilot protects private pages and APIs before any browser session', async ({
  request,
  baseURL,
}) => {
  for (const path of ['/inbox', '/stats', '/settings', '/admin', '/admin/feedback']) {
    const workspace = await request.get(path, { maxRedirects: 0 });
    expect(workspace.status()).toBe(307);
    expect(new URL(workspace.headers().location, workspace.url()).pathname).toBe('/sign-in');
    expect(workspace.headers()['cache-control']).toContain('no-store');
  }

  for (const path of ['/api/profile', '/api/session/access', '/api/admin/workspaces']) {
    const response = await request.get(path, {
      headers: {
        Authorization: 'Bearer untrusted',
        'x-workos-session': 'untrusted',
        'x-workos-middleware': 'true',
      },
    });
    expect(response.status()).toBe(401);
    expect(response.headers()['cache-control']).toContain('no-store');
  }
  const upload = await request.post('/api/profile/resume/preview', {
    headers: { Origin: new URL(baseURL!).origin, 'Content-Type': 'text/plain' },
    data: 'Résumé text',
  });
  expect(upload.status()).toBe(401);
  const clip = '/landing/light-desktop.mp4';
  for (const path of [
    '/inbox',
    '/auth/callback',
    '/privacy',
    '/contact',
    '/api/profile/resume/preview',
    clip,
  ]) {
    const response = await request.post(path, { headers: { Origin: 'https://other.example' } });
    expect(response.status()).toBe(403);
  }
  const video = await request.get(clip, { headers: { Range: 'bytes=0-31' }, maxRedirects: 0 });
  expect(video.status()).toBe(206);
  expect(video.headers()['content-type']).toBe('video/mp4');

  const icon = await request.get('/icon.svg', { maxRedirects: 0 });
  expect(icon.status()).toBe(200);
  expect(icon.headers()['content-type']).toContain('image/svg+xml');
});

test.describe('desktop Google signup', () => {
  test.use({ isMobile: false, hasTouch: false, viewport: { width: 1280, height: 860 } });

  test('keeps the Google chooser and hosted verification in the same tab', async ({ page }) => {
    await page.context().setExtraHTTPHeaders({ 'x-fixture-auth': 'verify-google' });
    await page.goto('/auth/start?mode=sign-up');
    await page.getByRole('link', { name: 'Continue with Google' }).click({ noWaitAfter: true });
    const chooseAccount = page.getByRole('button', { name: 'Continue as Pilot Tester' });
    await expect(chooseAccount).toBeVisible();
    const hosted = page.waitForRequest((request) => {
      const url = new URL(request.url());
      return (
        url.pathname === '/user_management/authorize' &&
        url.searchParams.get('provider') === 'authkit'
      );
    });
    await chooseAccount.click();
    expect(new URL((await hosted).url()).searchParams.get('screen_hint')).toBe('sign-in');
    await page.getByRole('button', { name: 'Verify email' }).click();
    await expect(page).toHaveURL('/inbox');
    expect(page.context().pages()).toEqual([page]);
    expect(
      (await page.context().cookies()).some((cookie) => cookie.name.includes('rolewatch.')),
    ).toBe(false);
  });
});

test('an invitation opens Rolewatch with the configured sign-up methods', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await expect(page).toHaveURL('/sign-in?mode=invite');
  await expect(page.getByText('Rolewatch is invite-only during beta.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Request an invite' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Privacy notice' })).toHaveAttribute(
    'href',
    '/privacy',
  );
  await expect(page.getByLabel('Confirm password')).toBeVisible();
  await expect(page.getByText('or', { exact: true })).toBeVisible();
  for (const [label, provider] of [
    ['Google', 'GoogleOAuth'],
    ['Microsoft', 'MicrosoftOAuth'],
    ['LinkedIn', 'LinkedInOAuth'],
    ['Apple', 'AppleOAuth'],
  ]) {
    const link = page.getByRole('link', { name: `Continue with ${label}` });
    await link.locator('img').evaluate((image: HTMLImageElement) => image.decode());
    const href = await link.getAttribute('href');
    const start = await page.request.get(href!, { maxRedirects: 0 });
    const authorization = new URL(start.headers().location).searchParams;
    expect(authorization.get('provider')).toBe(provider);
    expect(authorization.get('screen_hint')).toBeNull();
  }
});

test('an existing user can sign in with email and return to sign-in after logout', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  await page.getByRole('link', { name: 'Continue with email' }).click();
  await expect(page.getByLabel('Email address')).toHaveValue('pilot@example.test');
  const password = page.getByLabel('Password');
  const submit = page.getByRole('button', { name: 'Sign in', exact: true });
  await password.fill('Incorrect password');
  await submit.click();
  await expect(page.getByRole('alert')).toBeVisible();
  await password.fill('Fixture password 74!');
  await submit.click();
  await expect(page).toHaveURL('/inbox');
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  const account = page.getByRole('dialog', { name: 'Menu' }).getByRole('region', {
    name: 'Account',
  });
  await expect(account.getByText('pilot@example.test')).toBeVisible();
  await account.getByRole('button', { name: 'Log out' }).click();
  await expect(page).toHaveURL('/sign-in');
  await expect(page.getByRole('link', { name: 'Continue with email' })).toBeVisible();
});

test('limits concurrent résumé previews while serving other requests', async ({ page }) => {
  await signIn(page);
  const origin = new URL(page.url()).origin;
  const preview = (client: number) =>
    page.request.post('/api/profile/resume/preview', {
      headers: { Origin: origin, 'Content-Type': 'text/plain', 'X-Real-IP': `192.0.2.${client}` },
      data: 'Résumé text',
    });

  const sameClient = Promise.all(Array.from({ length: 5 }, () => preview(1)));
  expect((await page.request.get('/api/session/access')).status()).toBe(200);
  const uploads = await sameClient;
  expect(uploads.map((response) => response.status()).sort()).toEqual([200, 200, 200, 200, 429]);
  expect(await uploads.find((response) => response.ok())?.json()).toEqual({
    preview: 'Résumé text',
  });
  expect(await uploads.find((response) => response.status() === 429)?.json()).toEqual({
    detail: 'Too many résumé uploads are in progress. Try again shortly.',
  });

  const allClients = await Promise.all(Array.from({ length: 17 }, (_, i) => preview(i + 1)));
  expect(allClients.map((response) => response.status()).sort()).toEqual([
    ...Array(16).fill(200),
    429,
  ]);
});

test('a new hosted password user finishes registration on Rolewatch', async ({ page }) => {
  await page.goto('/sign-in');
  await page.getByRole('link', { name: 'Continue with email' }).click();
  await page.getByLabel('Email address').fill('hosted@example.test');
  await page.getByLabel('Password').fill('Fixture password 74!');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page).toHaveURL('/sign-in?mode=invite&problem=password-confirmation');
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  expect((await page.context().cookies()).some((cookie) => cookie.name === 'wos-session')).toBe(
    false,
  );
  await fillSignupDetails(page, 'hosted@example.test');
  await submitSignupPasswords(page, 'Different password', 'Fixture password 74!');
  await expect(page.getByRole('main').getByRole('alert')).toHaveText('Passwords must match.');
  await submitSignupPasswords(page);
  await expect(page).toHaveURL('/inbox');
});

test('an invited email user corrects a rejected password and verifies before signing in', async ({
  page,
}) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'signup@example.test');
  await submitSignupPasswords(page, 'weak');
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'Choose a stronger password and try again.',
  );
  await submitSignupPasswords(page);
  await expect(page.getByRole('heading', { name: 'Verify your email' })).toBeVisible();
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  await page.reload();
  await expect(page.getByText('signup@example.test')).toBeVisible();
  await page.getByLabel('Verification code').fill('000000');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'That code is incorrect or expired.',
  );
  await page.getByLabel('Verification code').fill('123456');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page).toHaveURL('/inbox');
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('a denied signup can request an invite while signed out', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'uninvited@example.test');
  await submitSignupPasswords(page);
  await page.getByLabel('Verification code').fill('123456');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page.getByRole('main').getByRole('alert')).toContainText('Rolewatch invitation');
  expect((await page.context().cookies()).some((cookie) => cookie.name === 'wos-session')).toBe(
    false,
  );
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await expect(page.getByRole('heading', { name: 'Request a beta invite' })).toBeVisible();
});

test('email verification handles the WorkOS resend limit', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'resend@example.test');
  await submitSignupPasswords(page);
  const resend = page.getByRole('button', { name: 'Send a new code' });
  await resend.click();
  await expect(page.getByRole('status')).toHaveText('We sent a new code.');
  await resend.click();
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'Too many codes requested. Try again shortly.',
  );
});

test('the auth start route rejects other providers', async ({ request }) => {
  const response = await request.get('/auth/start?provider=GitHubOAuth', { maxRedirects: 0 });
  expect(response.status()).toBe(404);
});

test('Railway returns 503 when WorkOS is disabled', async ({ request }) => {
  test.skip(!unconfiguredOrigin, 'Requires the unconfigured Railway fixture');

  await expect(async () => {
    for (const path of ['/', '/privacy', '/contact', '/api/health']) {
      const response = await request.get(unconfiguredOrigin + path, { maxRedirects: 0 });
      expect(response.status()).toBe(503);
      expect(response.headers()['cache-control']).toContain('no-store');
    }
  }).toPass({ timeout: 10_000 });
});
