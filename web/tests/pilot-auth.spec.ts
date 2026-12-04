import { expect, test, type Page } from '@playwright/test';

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
    const headerBottom = document.querySelector('header')!.getBoundingClientRect().bottom;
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

async function signIn(page: Page, baseURL: string | undefined) {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  const startPath = await page
    .getByRole('link', { name: 'Continue with Google' })
    .getAttribute('href');
  if (!startPath) throw new Error('Sign-in link is missing');
  await finishAuth(page, baseURL, startPath, 'sign-in');
}

async function finishAuth(
  page: Page,
  baseURL: string | undefined,
  startPath: string,
  screenHint: 'sign-in' | 'sign-up',
) {
  if (!baseURL) throw new Error('WorkOS pilot base URL is required');
  const start = await page.request.get(startPath, { maxRedirects: 0 });
  expect(start.status()).toBe(307);
  const authorization = new URL(start.headers().location);
  const callback = new URL('/auth/callback', baseURL);
  expect(authorization.searchParams.get('redirect_uri')).toBe(callback.href);
  expect(authorization.searchParams.get('screen_hint')).toBe(screenHint);
  const state = authorization.searchParams.get('state');
  expect(state).toBeTruthy();
  if (!state) throw new Error('Authorization state is missing');
  callback.searchParams.set('state', state);
  callback.searchParams.set('code', 'browser-test-code');
  await page.goto(callback.href);
  await expect(page).toHaveURL(new URL('/app', baseURL).href);
}

test('successful sign-in lands in the workspace', async ({ page, baseURL }) => {
  await signIn(page, baseURL);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('the invitation opens Rolewatch before starting Google sign-up', async ({ page, baseURL }) => {
  await page.goto('/auth/start?mode=sign-up');
  await expect(page).toHaveURL('/sign-in?mode=invite');
  await expect(page.getByRole('heading', { name: 'Sign up for Rolewatch' })).toBeVisible();
  const startPath = await page
    .getByRole('link', { name: 'Continue with Google' })
    .getAttribute('href');
  if (!startPath) throw new Error('Sign-up link is missing');
  await finishAuth(page, baseURL, startPath, 'sign-up');
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('a saved invitation stays visible after the overview refreshes', async ({ page, baseURL }) => {
  await signIn(page, baseURL);
  const workspaces = '**/api/admin/workspaces';
  let overviewReads = 0;
  await page.route(workspaces, async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    delete overview.emailed_invitations;
    delete overview.pending_invitation_details;
    overview.providers.openai.calls = ++overviewReads;
    await route.fulfill({ response, json: overview });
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
  await expect(pending.and(page.locator('.pilot-admin-table ~ section'))).toBeVisible();

  await page.unroute(workspaces);
  await page.reload();
  await expect(pending.getByText(email, { exact: true })).toBeVisible();
});

async function submitInviteRequest(page: Page, email: string) {
  await page.goto('/sign-in');
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await page.getByRole('textbox', { name: 'Google account email' }).fill(email);
  await page.getByRole('button', { name: 'Submit request' }).click();
  await expect(page.getByRole('status')).toContainText('Request received.');
}

test('a visitor’s request can be approved and emailed from Pilot Admin', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const email = `request-${Date.now()}@example.test`;
  await submitInviteRequest(page, email);
  await signIn(page, baseURL);
  const direct = await page.request.post('/api/invite-requests', {
    headers: { Origin: baseURL! },
    data: { email },
  });
  expect(direct.status()).toBe(404);
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const approve = requests.getByRole('button', { name: `Invite ${email}` });
  await approve.click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await expect(dialog.getByRole('textbox', { name: 'Google account email' })).toHaveValue(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();
  await expect(approve).toHaveCount(0);
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  await expect(pending.getByText(email, { exact: true })).toBeVisible();
  await expect(pending.getByRole('listitem').filter({ hasText: email })).toContainText(
    'Email sent',
  );
  await expect(pending.getByRole('button', { name: 'Copy invite link' })).toHaveCount(0);
});

async function holdAdminAction(page: Page, path: string) {
  const { promise: pending, resolve: release } = Promise.withResolvers<void>();
  await page.route(`**/api/admin/${path}`, async (route) => {
    await pending;
    await route.continue();
  });
  return release;
}

test('Pilot Admin can decline requests independently and restore focus after the last one', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 390, height: 430 });
  const stamp = Date.now();
  const email = `decline-${stamp}@example.test`;
  const otherEmail = `other-${stamp}@example.test`;
  await submitInviteRequest(page, email);
  await submitInviteRequest(page, otherEmail);

  await signIn(page, baseURL);
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.invite_requests = overview.invite_requests.filter((request: { email: string }) =>
      [email, otherEmail].includes(request.email),
    );
    await route.fulfill({ response, json: overview });
  });
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const decline = requests.getByRole('button', { name: `Decline ${email}` });
  const otherDecline = requests.getByRole('button', { name: `Decline ${otherEmail}` });
  const release = await holdAdminAction(page, 'invite-requests/decline');
  try {
    await decline.click();
    await expect(decline).toBeDisabled();
    await expect(otherDecline).toBeEnabled();
    await expect(otherDecline).toHaveText('Decline');
  } finally {
    release();
  }
  await expect(requests.getByText(email, { exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.reload();
  await expect(otherDecline).toBeVisible();
  await expect(requests.getByText(email, { exact: true })).toHaveCount(0);

  const inviteUser = page.getByRole('button', { name: 'Invite user', exact: true });
  await otherDecline.focus();
  await otherDecline.evaluate((button) => button.scrollIntoView({ block: 'center' }));
  await expect(inviteUser).not.toBeInViewport();

  await otherDecline.press('Enter');
  await expect(requests).toHaveCount(0);
  await expect(page.getByRole('status').filter({ hasText: 'Request declined.' })).toBeVisible();
  await expect(inviteUser).toBeFocused();
  await expect(inviteUser).toBeInViewport({ ratio: 1 });
});

test('Pilot Admin can retry, resend, and cancel a pending invitation', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await signIn(page, baseURL);
  await page.goto('/admin');
  const email = `retry-${Date.now()}@example.test`;
  const otherEmail = 'someone-with-a-much-longer-address@example.test';
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await dialog.getByRole('textbox', { name: 'Google account email' }).fill(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();

  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const earlier = pending.getByRole('listitem').filter({ hasText: email });
  await expect(pending.getByRole('alert')).toContainText(email);
  await expect(earlier).toContainText('Email not sent');
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.pending_invitations.push(otherEmail);
    overview.pending_invitation_details[otherEmail] = { approved_at: null, email_sent_at: null };
    await route.fulfill({ response, json: overview });
  });
  await page.reload();
  const sendEmail = earlier.getByRole('button', { name: `Send email to ${email}` });
  const otherSend = pending.getByRole('button', { name: `Send email to ${otherEmail}` });
  await expect(otherSend).toBeVisible();
  const release = await holdAdminAction(page, 'invitations/email');
  try {
    await sendEmail.click();
    await expect(sendEmail).toBeDisabled();
    await expect(sendEmail).toHaveText('Sending…');
    await expect(otherSend).toBeEnabled();
    await expect(otherSend).toHaveText('Send email');
    const sendBox = await sendEmail.boundingBox();
    const otherBox = await otherSend.boundingBox();
    if (!sendBox || !otherBox) throw new Error('Both invitation actions must be visible');
    expect(sendBox.x + sendBox.width).toBeCloseTo(otherBox.x + otherBox.width, 0);
  } finally {
    release();
  }
  await expect(earlier).toContainText('Email sent');
  const resendRequest = page.waitForRequest(
    (request) =>
      request.url().endsWith('/api/admin/invitations/email') && request.method() === 'POST',
  );
  await earlier.getByRole('button', { name: `Resend email to ${email}` }).click();
  const resend = (await resendRequest).postDataJSON();
  expect(resend).toEqual({
    email,
    approved_at: expect.any(String),
    resend_if_sent_at: expect.any(String),
  });
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation resent to ${email}.` }),
  ).toBeVisible();
  const cancel = earlier.getByRole('button', { name: `Cancel invite for ${email}` });
  page.once('dialog', (confirmation) => confirmation.dismiss());
  await cancel.click();
  await expect(earlier).toContainText('Email sent');
  const cancelRequest = page.waitForRequest(
    (request) =>
      request.url().endsWith('/api/admin/invitations/cancel') && request.method() === 'POST',
  );
  page.once('dialog', (confirmation) => confirmation.accept());
  await cancel.click();
  expect((await cancelRequest).postDataJSON()).toEqual({ email, approved_at: resend.approved_at });
  await expect(earlier).toHaveCount(0);
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation canceled for ${email}.` }),
  ).toBeVisible();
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
