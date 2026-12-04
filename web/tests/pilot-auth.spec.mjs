import { expect, test } from '@playwright/test';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('pilot protects private pages and APIs before any browser session', async ({ request }) => {
  for (const path of ['/app', '/app?view=profile', '/admin']) {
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
  const clip = '/landing/light-desktop.mp4';
  for (const path of ['/app', clip]) {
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

test('the hosted landing, invite sign-in, and bad callback fit mobile Chrome', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute(
    'href',
    '/sign-in',
  );
  await expect(page.getByRole('link', { name: 'Sign up', exact: true })).toHaveCount(0);
  await page.getByRole('link', { name: 'Find my matches' }).first().click();
  await expect(page.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute(
    'href',
    '/auth/start',
  );
  await expect(page.getByText('Rolewatch is invite-only during beta.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'About Rolewatch' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const centerOffset = await page.getByRole('main').evaluate((main) => {
    const { top, bottom } = main.getBoundingClientRect();
    const headerBottom = document.querySelector('header').getBoundingClientRect().bottom;
    return Math.abs((top + bottom) / 2 - (headerBottom + innerHeight) / 2);
  });
  expect(centerOffset, 'sign-in content is centered below the header').toBeLessThanOrEqual(2);
  await page.goto('/auth/callback?code=untrusted&state=untrusted');
  await expect(page.getByRole('alert').filter({ hasText: 'couldn’t sign you in' })).toBeVisible();
  await page.goto('/sign-in?problem=invite');
  await expect(page.getByRole('main').getByRole('alert')).toContainText(
    'Use the Google account that received your Rolewatch invitation.',
  );
});

async function signIn(page, baseURL) {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  const startPath = await page
    .getByRole('link', { name: 'Continue with Google' })
    .getAttribute('href');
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
}

test('successful sign-in lands in the workspace', async ({ page, baseURL }) => {
  await signIn(page, baseURL);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('a saved invitation stays visible while the API is on the previous release', async ({
  page,
  baseURL,
}) => {
  await signIn(page, baseURL);
  const workspaces = '**/api/admin/workspaces';
  let overviewReads = 0;
  await page.route(workspaces, async (route) => {
    const response = await route.fetch();
    const { pending_invitations, ...previousRelease } = await response.json();
    previousRelease.providers.openai.calls = ++overviewReads;
    await route.fulfill({ response, json: previousRelease });
  });
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await page.getByRole('link', { name: 'Admin', exact: true }).click();
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  const email = `invite-${Date.now()}@example.test`;
  await dialog.getByRole('textbox', { name: 'Google account email' }).fill(email);
  const refresh = page.waitForResponse((response) =>
    response.url().endsWith('/api/admin/workspaces'),
  );
  await dialog.getByRole('button', { name: 'Create invitation' }).click();
  const overview = await (await refresh).json();
  await expect(page.getByText('OpenAI calls today', { exact: true }).locator('..')).toContainText(
    String(overview.providers.openai.calls),
  );
  await expect(dialog).toBeHidden();
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  await expect(pending.getByText(email, { exact: true })).toBeVisible();
  await expect(pending.getByRole('button', { name: 'Copy invite link' })).toBeVisible();

  await page.unroute(workspaces);
  await page.reload();
  await expect(pending.getByText(email, { exact: true })).toBeVisible();
});

test('a visitor’s request can be approved from Pilot Admin', async ({ page, baseURL }) => {
  const email = `request-${Date.now()}@example.test`;
  await page.goto('/sign-in');
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await page.getByRole('textbox', { name: 'Google account email' }).fill(email);
  await page.getByRole('button', { name: 'Submit request' }).click();
  await expect(page.getByRole('status')).toContainText('Request received.');

  await signIn(page, baseURL);
  const direct = await page.request.post('/api/invite-requests', {
    headers: { Origin: baseURL },
    data: { email },
  });
  expect(direct.status()).toBe(404);
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const approve = requests.getByRole('button', { name: `Invite ${email}` });
  await approve.click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await expect(dialog.getByRole('textbox', { name: 'Google account email' })).toHaveValue(email);
  await dialog.getByRole('button', { name: 'Create invitation' }).click();
  await expect(approve).toHaveCount(0);
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  await expect(pending.getByText(email, { exact: true })).toBeVisible();
  await expect(pending.getByRole('button', { name: 'Copy invite link' })).toBeVisible();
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
