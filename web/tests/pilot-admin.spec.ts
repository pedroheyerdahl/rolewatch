import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import { signIn } from './pilot';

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

  await page.getByRole('button', { name: 'Unblock workspace' }).click();
  const undo = page.getByRole('dialog', { name: 'Unblock workspace?' });
  await undo.getByRole('textbox', { name: 'Reason' }).fill('Resolved');
  await undo.getByRole('button', { name: 'Unblock workspace' }).click();
  await expect(undo).toBeHidden();
  expect(patches.at(-1)).toEqual({ blocked: false, reason: 'Resolved' });
  await expect(seats).toHaveText('2 of 2');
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
            started_at: '2026-12-11T05:00:00Z',
            finished_at: null,
            subset: false,
            left_unread: 120,
            read: 180,
            failed: 2,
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

test('Admin lists each account’s use, sorts them and fits every width', async ({ page }) => {
  await signIn(page);
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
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
