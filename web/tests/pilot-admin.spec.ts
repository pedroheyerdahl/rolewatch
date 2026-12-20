import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import { guidePaths, holdAdminAction, landingEvents, signIn, submitInviteRequest } from './pilot';

test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('a direct visit to Admin can retry the workspace queue counts', async ({ page }) => {
  await signIn(page);
  let unavailable = true;
  await page.route('**/api/jobs/metadata?scope=queues', (route) =>
    unavailable
      ? route.fulfill({ status: 502, json: { detail: 'Rolewatch API is unavailable' } })
      : route.fulfill({ json: { totals: { review: 12 } } }),
  );
  await page.goto('/admin');
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load inbox counts.' });
  await expect(alert).toBeVisible();
  unavailable = false;
  await alert.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(alert).toBeHidden();
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Job inbox 12', exact: true })).toBeVisible();
});

test('filters Admin workspaces by status', async ({ page }) => {
  await signIn(page);
  await page.goto('/admin');
  const seats = page.getByText('Workspaces', { exact: true }).locator('..').getByRole('definition');
  await expect(seats).toHaveText('1');
  const status = page.getByRole('combobox', { name: 'Status', exact: true });
  await chooseOption(status, 'Blocked');
  await expect(page.getByText('No workspaces match.')).toBeVisible();
  await chooseOption(status, 'All');
  await expect(
    page.getByRole('table', { name: 'Workspace activity and provider usage' }),
  ).toBeVisible();
});

test('Pilot Admin blocks and unblocks another workspace, never its own', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const other = {
    id: 'other',
    auth_subject: 'user_other',
    email: 'other@example.test',
    invite_source: null,
    joined_at: null,
    last_activity_at: null,
    blocked_at: null as string | null,
    is_self: false,
    last_admin_action: null,
    matches: 0,
    applications: 0,
    opened_posts: 0,
    skipped: 0,
    openai_calls: 0,
    openai_estimated_dollars: null,
    exa_calls: 0,
    exa_estimated_dollars: null,
  };
  const patches: unknown[] = [];
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.workspaces.push(other);
    overview.workspace_limit = 2;
    overview.occupied_seats = other.blocked_at ? 1 : 2;
    overview.invitations.push({
      email: 'pending@example.test',
      approved_at: null,
      email_sent_at: null,
    });
    await route.fulfill({ response, json: overview });
  });
  await page.route('**/api/admin/workspaces/other', async (route) => {
    const body = route.request().postDataJSON();
    patches.push(body);
    other.blocked_at = body.blocked ? '2026-12-10T12:00:00Z' : null;
    await route.fulfill({ json: { blocked: body.blocked } });
  });
  await signIn(page);
  await page.goto('/admin');

  const usage = page.getByRole('table', { name: 'Workspace activity and provider usage' });
  await expect(usage.getByRole('columnheader', { name: 'Matches', exact: true })).toBeVisible();
  await expect(usage.getByRole('columnheader', { name: 'Searches', exact: true })).toHaveCount(0);

  const seats = page.getByText('Workspaces', { exact: true }).locator('..').getByRole('definition');
  const sendEmail = page.getByRole('button', { name: 'Send email to pending@example.test' });
  const warning = page.getByText('You can send more invitations when a workspace slot opens.');
  await page.getByRole('button', { name: 'pilot@example.test' }).click();
  await expect(page.getByRole('button', { name: 'Block workspace' })).toHaveCount(0);

  await page.getByRole('button', { name: 'other@example.test' }).click();
  const open = page.getByRole('button', { name: 'Block workspace' });
  await open.click();
  const dialog = page.getByRole('dialog', { name: 'Block workspace?' });
  const submit = dialog.getByRole('button', { name: 'Block workspace' });
  await expect(submit).toBeDisabled();
  await dialog.getByRole('textbox', { name: 'Reason' }).fill('Abuse report');
  await submit.click();
  await expect(dialog).toBeHidden();
  expect(patches).toEqual([{ blocked: true, reason: 'Abuse report' }]);

  await expect(seats).toHaveText('1 of 2');
  await expect(sendEmail).toBeVisible();
  await expect(warning).toHaveCount(0);

  await page.getByRole('button', { name: 'Unblock workspace' }).click();
  const undo = page.getByRole('dialog', { name: 'Unblock workspace?' });
  await undo.getByRole('textbox', { name: 'Reason' }).fill('Resolved');
  await undo.getByRole('button', { name: 'Unblock workspace' }).click();
  await expect(undo).toBeHidden();
  expect(patches.at(-1)).toEqual({ blocked: false, reason: 'Resolved' });
  await expect(seats).toHaveText('2 of 2');
  await expect(warning).toBeVisible();
  await expect(sendEmail).toHaveCount(0);
});

test('Pilot Admin explains why an invitation was not saved', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const outcomes = [
    [
      'blocked',
      'blocked@example.test',
      '{name} has a blocked workspace. Unblock it to restore access.',
    ],
    ['already_joined', 'joined@example.test', '{name} already has access.'],
    ['already_used', 'used@example.test', '{name} has an invitation that was already used.'],
  ] as const;
  let next = 0;
  await page.route('**/api/admin/invitations/approve', async (route) => {
    const [status, email] = outcomes[next++];
    await route.fulfill({ json: { status, email, workspace_id: 'pilot-workspace' } });
  });
  await signIn(page);
  await page.goto('/admin');
  for (const [, email, message] of outcomes) {
    await page.getByRole('button', { name: 'Invite user' }).click();
    const dialog = page.getByRole('dialog', { name: 'Invite user' });
    await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
    await dialog.getByRole('button', { name: 'Approve and email' }).click();
    await expect(dialog).toContainText(message.replace('{name}', email));
    if (email.startsWith('blocked')) {
      await dialog.getByRole('button', { name: 'View workspace' }).click();
      await expect(dialog).toBeHidden();
    } else {
      await dialog.getByRole('button', { name: 'Done' }).click();
    }
  }
});

test('Admin shows index crawls and cancels a stuck matching pass', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const pass = {
    id: 'pass-1',
    workspace_id: 'other',
    email: 'other@example.test',
    kind: 'search',
    state: 'screening',
    error: null,
    created_at: '2026-12-11T05:10:00Z',
    finished_at: null,
    total: 40,
    checked: 12,
    matches: 3,
    waiting: 28,
    resumes_at: '2026-12-12T00:00:00Z',
    wait_reasons: ['shared_inference'],
    issues: [],
  };
  let cancelled = 0;
  await page.route('**/api/admin/crawls', (route) =>
    route.fulfill({
      json: {
        index: { active_sources: 3, paused_sources: 1, open_openings: 1200, new_on_last_crawl: 40 },
        crawls: [
          {
            id: 7,
            scope: 'workday',
            state: 'running',
            slot: '2026-12-11T05:00:00Z',
            started_at: '2026-12-11T05:00:00Z',
            finished_at: null,
            subset: false,
            sources: 300,
            failed_sources: null,
            left_unread: 120,
            read: 180,
            failed: 2,
            seen: 9000,
            new_openings: 40,
            closed: 12,
            failures: [{ error: 'MovingListing', sources: 2 }],
          },
        ],
      },
    }),
  );
  await page.route('**/api/admin/match-passes', (route) =>
    route.fulfill({ json: { match_runs: [pass] } }),
  );
  await page.route('**/api/admin/workspaces/other/runs/pass-1/cancel', (route) => {
    cancelled++;
    Object.assign(pass, { state: 'cancelled', waiting: 0, resumes_at: null });
    return route.fulfill({ json: { cancelled: true } });
  });
  await signIn(page);
  await page.goto('/admin');
  await expect(page.getByRole('table', { name: 'Index crawls' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Index crawls', exact: true }).click();
  await expect(page).toHaveURL('/admin/crawls');
  await expect(page.getByRole('definition').filter({ hasText: '1,200' })).toBeVisible();
  const crawls = page.getByRole('table', { name: 'Index crawls' });
  await expect(crawls.getByRole('rowheader', { name: 'Workday' })).toBeVisible();
  await expect(crawls.getByText('120 left unread')).toBeVisible();
  await crawls.getByRole('button', { name: 'Details' }).click();
  await expect(crawls.getByText('2 sources: MovingListing')).toBeVisible();
  await page.getByRole('link', { name: 'Matching passes', exact: true }).click();
  const passes = page.getByRole('table', { name: 'Matching passes' });
  await expect(passes.getByText('12 of 40')).toBeVisible();
  await passes.getByRole('button', { name: 'Details' }).click();
  await passes.getByRole('button', { name: 'Cancel pass' }).click();
  await expect.poll(() => cancelled).toBe(1);
  await expect(passes.getByText('Cancelled', { exact: true })).toBeVisible();
});

test('an invitation saved without a seat count stays visible after refresh', async ({ page }) => {
  await signIn(page);
  const workspaces = '**/api/admin/workspaces';
  let overviewReads = 0;
  await page.route(workspaces, async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    delete overview.occupied_seats;
    overview.workspace_limit = 2;
    overview.spend.today = ++overviewReads;
    overview.workspaces.push({
      ...overview.workspaces[0],
      id: 'first',
      auth_subject: 'user_first',
      email: 'aaa@example.test',
      is_self: false,
      openai_calls: 0,
      openai_estimated_dollars: null,
      exa_calls: 0,
      exa_estimated_dollars: null,
    });
    await route.fulfill({ response, json: overview });
  });
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await page.getByRole('link', { name: 'Admin', exact: true }).click();
  await expect(page).toHaveURL('/admin');
  await expect(page.getByRole('heading', { level: 1, name: 'Admin', exact: true })).toBeVisible();
  const usage = page.getByRole('table', { name: 'Workspace activity and provider usage' });
  await test.step('shows job counts and fits a saved admin note', async () => {
    const account = usage.getByRole('row', { name: /pilot@example\.test/ });
    for (const [label, count] of [
      ['Post opened', '17'],
      ['Applied', '7'],
      ['Skipped', '4'],
    ]) {
      await expect(account.locator(`td[data-label="${label}"]`)).toHaveText(count);
    }
    await expect(account.getByText('Active', { exact: true })).toHaveCount(0);
    await account.getByRole('button', { name: 'pilot@example.test' }).click();
    const note = usage.locator('dd').filter({ hasText: 'https://support.example.test/case/' });
    const overflow = await note.evaluate((element) => {
      const range = document.createRange();
      range.selectNode(element.firstChild!);
      return (
        range.getBoundingClientRect().right -
        element.closest('.pilot-admin-table')!.getBoundingClientRect().right
      );
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
  // The phone layout hides the column headers, so sort through the picker that shares their state.
  const accountOrder = () => usage.locator('tbody tr button.pilot-admin-account').allInnerTexts();
  await chooseOption(page.getByRole('combobox', { name: 'Sort by', exact: true }), 'Account');
  expect(await accountOrder()).toEqual(['aaa@example.test', 'pilot@example.test']);
  await page.getByRole('button', { name: 'Ascending' }).click();
  expect(await accountOrder()).toEqual(['pilot@example.test', 'aaa@example.test']);
  await expect(
    usage.getByRole('cell', { name: '127 calls $0.70 estimated', exact: true }),
  ).toBeVisible();
  await expect(
    usage.getByRole('cell', { name: '73 calls $1,234.56 estimated', exact: true }),
  ).toBeVisible();
  await expect(page.getByText('Workspaces', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  const email = `invite-${Date.now()}@example.test`;
  await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
  const refresh = page.waitForResponse((response) =>
    response.url().endsWith('/api/admin/workspaces'),
  );
  await dialog.getByRole('button', { name: 'Create invitation' }).click();
  const overview = await (await refresh).json();
  await expect(page.getByText('AI spend today', { exact: true }).locator('..')).toContainText(
    `$${overview.spend.today}.00`,
  );
  await expect(dialog).toBeHidden();
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const invitation = pending.getByRole('listitem').filter({ hasText: email });
  const sendEmail = invitation.getByRole('button', { name: `Send email to ${email}` });
  await expect(invitation).toContainText('Email not sent');
  await expect(sendEmail).toHaveCount(0);
  await expect(
    pending.getByText('You can send more invitations when a workspace slot opens.'),
  ).toHaveCount(0);
  await expect(pending.and(page.locator('.pilot-admin-table ~ section'))).toBeVisible();

  await page.unroute(workspaces);
  await page.reload();
  await expect(sendEmail).toBeVisible();

  await test.step('fits the Exa column in Spanish at a narrow desktop width', async () => {
    await page.setViewportSize({ width: 1096, height: 880 });
    await page.context().addCookies([{ name: 'rolewatch-locale', value: 'es', url: page.url() }]);
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('lang', 'es');
    const frame = page.locator('.pilot-admin-table');
    await expect(frame.locator('td[data-label="Exa"]').first()).toBeVisible();
    await expect
      .poll(() => frame.evaluate((element) => element.scrollWidth - element.clientWidth))
      .toBe(0);
  });
});

test('landing analytics records the invite click and the successful request separately', async ({
  page,
}) => {
  const events = await landingEvents(page);

  await page.goto('/?utm_source=community');
  await page.getByRole('link', { name: 'Request an invite' }).first().click();
  await expect(page.getByRole('heading', { name: 'Request a beta invite' })).toBeVisible();
  expect(await events()).toEqual(['invite-cta-clicked']);

  await submitInviteRequest(page, `analytics-${Date.now()}@example.test`);
  await expect.poll(events).toEqual(['invite-cta-clicked', 'invite-request-submitted']);
});

test('a visitor’s request can be approved and emailed from Pilot Admin', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const email = `request-${Date.now()}@example.test`;
  const source = '?utm_source=community';
  await page.goto(`/${source}`);
  await expect(page.getByRole('link', { name: 'Guides', exact: true })).toHaveCount(1);
  await page
    .getByRole('navigation', { name: 'Footer' })
    .getByRole('link', { name: 'Guides', exact: true })
    .click();
  const english = page.locator(`h2 a[href="${guidePaths.en}${source}"]`);
  const topic = page.getByRole('region').filter({ has: english });
  await expect(topic.locator('a[hreflang]:not([hreflang="en"])')).toHaveCount(0);
  await english.click();
  const examples = page.locator('table[aria-labelledby="location-examples"]');
  await expect(examples.getByRole('rowheader').first()).toBeVisible();
  await page.getByLabel('Language', { exact: true }).click();
  await page.getByRole('link', { name: 'Español', exact: true }).click();
  await expect(page).toHaveURL(`${guidePaths.es}${source}`);
  await page.getByLabel('Idioma', { exact: true }).click();
  await page.getByRole('link', { name: 'Português', exact: true }).click();
  await expect(page).toHaveURL(`${guidePaths['pt-BR']}${source}`);
  await expect(page.getByRole('link', { name: 'Todos os guias' })).toHaveAttribute(
    'href',
    `/guides${source}`,
  );
  await page.locator(`article a[href="/pt-br${source}"]`).first().click();
  await expect(page.getByRole('link', { name: 'Pedir um convite' }).first()).toHaveAttribute(
    'href',
    '/sign-in?request=invite&utm_source=community',
  );
  await page.getByRole('link', { name: 'Entrar', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Entrar no Rolewatch' })).toBeVisible();
  await page.getByLabel('Idioma', { exact: true }).click();
  await page.getByRole('button', { name: 'English', exact: true }).click();
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await submitInviteRequest(page, email);
  await signIn(page);
  const direct = await page.request.post('/api/invite-requests', {
    headers: { Origin: baseURL! },
    data: { email },
  });
  expect(direct.status()).toBe(404);
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const visitor = requests.getByRole('listitem').filter({ hasText: email });
  await expect(visitor).toContainText('Source: community');
  const approve = visitor.getByRole('button', { name: `Invite ${email}` });
  await approve.click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await expect(dialog.getByRole('textbox', { name: 'Email address' })).toHaveValue(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();
  await expect(approve).toHaveCount(0);
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const pendingInvite = pending.getByRole('listitem').filter({ hasText: email });
  await expect(pendingInvite).toContainText('Email sent');
  await expect(pendingInvite).toContainText('Source: community');
  await expect(pending.getByRole('button', { name: 'Copy invite link' })).toHaveCount(0);
});

test('Pilot Admin can decline requests independently and restore focus after the last one', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 430 });
  const stamp = Date.now();
  const email = `decline-${stamp}@example.test`;
  const otherEmail = `other-${stamp}@example.test`;
  await page.goto('/sign-in?request=invite');
  await submitInviteRequest(page, email);
  await page.reload();
  await submitInviteRequest(page, otherEmail);

  await signIn(page);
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

test('Pilot Admin can retry, resend, and cancel a pending invitation', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await signIn(page);
  await page.goto('/admin');
  const email = `retry-${Date.now()}@example.test`;
  const otherEmail = 'someone-with-a-much-longer-address@example.test';
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();

  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const earlier = pending.getByRole('listitem').filter({ hasText: email });
  await expect(pending.getByRole('alert')).toContainText(email);
  await expect(earlier).toContainText('Email not sent');
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.invitations.push({ email: otherEmail, approved_at: null, email_sent_at: null });
    await route.fulfill({ response, json: overview });
  });
  await page.reload();
  const sendEmail = earlier.getByRole('button', { name: `Send email to ${email}` });
  const cancel = earlier.getByRole('button', { name: `Cancel invite for ${email}` });
  const otherSend = pending.getByRole('button', { name: `Send email to ${otherEmail}` });
  await expect(otherSend).toBeVisible();
  const release = await holdAdminAction(page, 'invitations/email');
  try {
    await sendEmail.click();
    await expect(sendEmail).toBeDisabled();
    await expect(sendEmail).toHaveText('Sending…');
    await expect(cancel).toBeDisabled();
    await expect(cancel).toHaveCSS('opacity', '1');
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
  await earlier.getByRole('button', { name: `Resend email to ${email}` }).click();
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation resent to ${email}.` }),
  ).toBeVisible();
  page.once('dialog', (confirmation) => confirmation.dismiss());
  await cancel.click();
  await expect(earlier).toContainText('Email sent');
  page.once('dialog', (confirmation) => confirmation.accept());
  await cancel.click();
  await expect(earlier).toHaveCount(0);
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation canceled for ${email}.` }),
  ).toBeVisible();
});
