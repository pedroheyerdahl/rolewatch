import { expect, test, type Page, type Route } from '@playwright/test';
import { chooseOption } from './choose-option';
import {
  browseResponse,
  mockBrowse,
  mockMatching,
  pollingJob,
  matchingStatus,
  mockMetadata,
  filteredMetadata,
  queueMetadata,
} from './responses.mjs';

test.beforeEach(({ page }) => mockMetadata(page));

async function mockJobWithVerdicts(page: Page) {
  const job = {
    ...pollingJob,
    outcome: 'strong',
    reason: 'Own the analytics warehouse.',
    fit: {
      role: 'target',
      requirements: 'gaps',
      location: 'eligible',
      pay: 'unknown',
    },
  };
  await mockMatching(page);
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill({
      json: {
        ...job,
        description: 'Build and maintain warehouse pipelines.',
        location_source: 'https://example.test/work-locations',
        hq_evidence: 'Our headquarters are in Amsterdam.',
        hq_source: 'https://example.test/about',
        role_level: {
          level: 'staff_principal',
          quote: 'Set data platform standards across three teams.',
          matches_target: true,
        },
      },
    }),
  );
}

test('dismissing application confirmation keeps the job in the inbox @mobile', async ({ page }) => {
  const job = {
    ...pollingJob,
    posting_url: 'https://example.test/job/apply',
    posting_clicked_at: '2026-11-24T12:00:00Z',
    application_prompt_dismissed: false,
  };
  await mockMatching(page);
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.route(`**/api/jobs/${job.id}/posting-click`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ action: 'dismiss' });
    job.application_prompt_dismissed = true;
    return route.fulfill({ json: { saved: true } });
  });

  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const question = detail.getByRole('group', { name: 'Did you apply?' });
  const jobPost = detail.getByRole('link', { name: /View job post/ });
  await card.click();
  await expect(question).toBeVisible();
  const skip = detail.getByRole('button', { name: 'Skip', exact: true });
  const postBox = (await jobPost.boundingBox())!;
  const skipBox = (await skip.boundingBox())!;
  const questionBox = (await question.boundingBox())!;
  expect(Math.abs(postBox.y - skipBox.y)).toBeLessThan(2);
  expect(questionBox.y).toBeGreaterThanOrEqual(postBox.y + postBox.height);
  expect(questionBox.height).toBeLessThanOrEqual(72);
  expect(questionBox.y - postBox.y - postBox.height).toBeLessThanOrEqual(16);
  await question.getByRole('button', { name: 'No', exact: true }).click();
  await expect(question).toHaveCount(0);

  await page.reload();
  await card.click();
  await expect(detail.getByText('Opened job post', { exact: true })).toBeVisible();
  await expect(question).toHaveCount(0);
  await expect(jobPost).toHaveClass('button-link');
  await expect(skip).toHaveClass('quiet');
  await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeVisible();
});

test('the inbox card leaves the screening verdicts and explanation to the details', async ({
  page,
}) => {
  await mockJobWithVerdicts(page);
  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(card).toHaveAttribute('aria-pressed', 'true');
  await expect(card.getByText('Selected', { exact: true })).toHaveCount(0);
  await expect(card.getByText('Ready to review', { exact: true })).toHaveCount(0);
  await expect(card.getByText('Remote · Brazil', { exact: true })).toBeVisible();
  await expect(card.getByText('Pay not disclosed', { exact: true })).toBeVisible();
  await expect(
    detail.getByText('Remote · Brazil · Pay not disclosed', { exact: true }),
  ).toBeVisible();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveCount(0);
  await expect(detail.getByText('Set application status', { exact: true })).toHaveCount(0);
  await expect(detail.getByText('Location and compensation', { exact: true })).toHaveCount(0);
  const locationEvidence = detail.getByText('Location evidence', { exact: true });
  const locationSource = detail.getByRole('link', { name: 'Work location source' });
  await expect(locationSource).toBeHidden();
  await locationEvidence.click();
  await expect(locationSource).toHaveAttribute('href', 'https://example.test/work-locations');
  await expect(detail.getByText('Our headquarters are in Amsterdam.')).toBeVisible();
  await expect(detail.getByRole('link', { name: 'Employer headquarters source' })).toHaveAttribute(
    'href',
    'https://example.test/about',
  );
  await expect(detail.getByText('Published compensation', { exact: true })).toHaveCount(0);
  await expect(detail.getByText('Full job description', { exact: true })).toBeVisible();
  await expect(detail.getByText('Build and maintain warehouse pipelines.')).toBeHidden();
  for (const text of [
    'Strong fit',
    'Role · Matches brief',
    'Requirements · Some gaps',
    'Location · Eligible',
    'Pay · Unclear',
    'Own the analytics warehouse.',
    'Staff / Principal · Matches target level',
    'Set data platform standards across three teams.',
  ]) {
    await expect(card.getByText(text, { exact: true })).toHaveCount(0);
    await expect(detail.getByText(text, { exact: true })).toBeVisible();
  }
});

for (const [view, path, eligibility] of [
  ['desktop inbox', '/inbox', 'eligible'],
  ['phone inbox @mobile', '/inbox', 'unknown'],
  ['applications', '/applications', 'eligible'],
] as const) {
  test(`${view} summarizes long location lists and keeps the full evidence`, async ({ page }) => {
    const application = path === '/applications';
    const summary = 'Remote · 18 locations';
    const places =
      'State of São Paulo / San José / Santo Domingo / Buenos Aires / Santiago / Bogota / Quito / Guatemala City / Tegucigalpa / Lima / Montevideo Department / Belize City / San Salvador / Toronto / Mexico City / Managua / Panama City / Milton';
    const location = `Remote · ${places}`;
    const postingUrl = 'https://example.test/posting';
    const job = {
      ...pollingJob,
      outcome: 'strong',
      status: application ? 'Submitted' : pollingJob.status,
      work_location: { arrangement: 'remote', places: places.split(' / '), posted: false },
      fit: { role: 'target', requirements: 'met', location: eligibility, pay: 'unknown' },
    };
    await mockMatching(page);
    await mockBrowse(page, () => [job]);
    await page.route(`**/api/jobs/${job.id}`, (route) =>
      route.fulfill({ json: { ...job, posting_url: postingUrl, location_source: postingUrl } }),
    );

    await page.goto(path);
    const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
    const detail = page.getByRole('complementary', { name: 'Job details' });
    const facts = `${summary} · Pay not disclosed`;
    await expect(card.getByText(application ? facts : summary, { exact: true })).toBeVisible();
    await expect(card.getByText(location)).toHaveCount(0);
    await card.click();
    await expect(detail.getByText(facts, { exact: true })).toBeVisible();
    const fullLocation = detail.getByText(location);
    await expect(fullLocation).toBeHidden();
    await detail
      .getByText(application ? 'Location and compensation' : 'Location evidence', { exact: true })
      .click();
    await expect(fullLocation).toBeVisible();
  });
}

test('mark applied saves the alternate and advances past its group', async ({ page }) => {
  const first = { ...pollingJob, posting_url: 'https://example.test/jobs/first' };
  const alternate = {
    ...first,
    id: 'alternate',
    posting_url: 'https://example.test/jobs/alternate',
  };
  const next = { ...pollingJob, id: 'next', title: 'Analytics Engineer' };
  const newer = { ...pollingJob, id: 'newer', title: 'Platform Engineer' };
  await mockMatching(page);
  await mockBrowse(page, () => [first, next]);
  await page.route(`**/api/jobs/${next.id}`, (route) => route.fulfill({ json: next }));
  await page.route(`**/api/jobs/${first.id}`, (route) =>
    route.fulfill({
      json: {
        ...first,
        alternate_postings: [{ id: alternate.id, title: alternate.title, location: 'Managua' }],
      },
    }),
  );
  await page.route(`**/api/jobs/${alternate.id}`, (route) => route.fulfill({ json: alternate }));
  const submission = Promise.withResolvers<Route>();
  await page.route('**/api/jobs/*/application', submission.resolve);
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await chooseOption(
    detail.getByRole('combobox', { name: 'Job posting' }),
    'Data Engineer (Managua)',
  );
  await expect(detail.getByRole('link', { name: /View job post/ })).toHaveAttribute(
    'href',
    alternate.posting_url,
  );
  // Hold the refresh so we can check that the cached queue advances first.
  const refresh = Promise.withResolvers<Route>();
  await page.route('**/api/jobs/browse?*', refresh.resolve);
  await detail.getByRole('button', { name: 'Mark applied' }).click();
  const save = await submission.promise;
  expect(save.request().method()).toBe('PATCH');
  expect(new URL(save.request().url()).pathname).toBe('/api/jobs/alternate/application');
  await page.getByRole('button', { name: /Data Engineer/ }).click();
  await save.fulfill({ json: { event_id: 1 } });
  const updatedBrowse = await refresh.promise;
  const nextHeading = detail.getByRole('heading', { name: next.title });
  try {
    await expect(nextHeading).toBeVisible();
  } finally {
    await updatedBrowse.fulfill({ json: browseResponse([newer, next]) });
  }
  await expect(page.getByRole('button', { name: /Platform Engineer/ })).toBeVisible();
  await expect(nextHeading).toBeVisible();
});

test('the phone inbox opens and closes details with screening verdicts @mobile', async ({
  page,
}) => {
  await mockJobWithVerdicts(page);
  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });

  await expect(card.getByText('Remote · Brazil', { exact: true })).toBeVisible();
  await expect(card.getByText('Pay not disclosed', { exact: true })).toBeVisible();
  const menu = page.getByRole('button', { name: 'Menu', exact: true });
  await expect(menu).toBeVisible();
  await expect(detail).toBeHidden();
  await card.focus();
  await card.press('Enter');
  await expect(detail.getByText('Pay · Unclear', { exact: true })).toBeVisible();
  await expect(card).toBeHidden();
  await expect(menu).toBeHidden();
  await expect(detail).toBeFocused();
  await page.keyboard.press('Tab');
  const close = detail.getByRole('button', { name: 'Close details' });
  await expect(close).toBeFocused();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Skip this role?' });
  const title = dialog.getByRole('heading');
  const cancel = dialog.getByRole('button', { name: 'Cancel' });
  await expect(title).toHaveCSS('font-size', '32px');
  await expect(title).toHaveCSS('font-weight', '400');
  await expect(cancel).toHaveCSS('min-height', '44px');
  await cancel.click();
  await close.press('Enter');
  await expect(card).toBeVisible();
  await expect(card).toBeFocused();
  await expect(menu).toBeVisible();
  await expect(detail).toBeHidden();
});

test('the phone inbox can close details after a load failure @mobile', async ({ page }) => {
  await mockJobWithVerdicts(page);
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) =>
    route.fulfill({
      status: 503,
      json: { detail: 'Job details unavailable' },
    }),
  );
  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await card.click();
  await expect(detail.getByRole('alert')).toHaveText(/Job details unavailable/);
  await expect(card).toBeHidden();
  await detail.getByRole('button', { name: 'Close details' }).click();
  await expect(detail).toBeHidden();
  await expect(card).toBeFocused();
});

test('company actions hide inbox jobs and keep saved jobs open @mobile', async ({ page }) => {
  const { promise: covering, resolve: releaseCover } = Promise.withResolvers<void>();
  const otherRole = {
    ...pollingJob,
    id: 'other-role',
    title: 'Analytics Engineer',
    company: pollingJob.company,
  };
  const alias = { ...pollingJob, id: 'alias', title: 'Platform Engineer', company: 'Example LLC' };
  let avoided = false;
  await mockMatching(page);
  const refresh = Promise.withResolvers<void>();
  await page.route('**/api/jobs/browse?*', async (route) => {
    if (avoided) await refresh.promise;
    await route.fulfill({
      json: browseResponse(avoided ? [otherRole] : [pollingJob, otherRole, alias]),
    });
  });
  for (const job of [pollingJob, otherRole]) {
    await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  }
  await page.route(`**/api/jobs/${pollingJob.id}/cover-company`, async (route) => {
    await covering;
    return route.fulfill({ json: { covered: true } });
  });
  await page.route('**/api/companies/block', (route) => {
    expect(route.request().method()).toBe('PUT');
    expect(route.request().postDataJSON()).toEqual({ name: pollingJob.company, blocked: true });
    avoided = true;
    return route.fulfill({ json: { name: 'example', blocked: true } });
  });

  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await card.click();
  const companyActions = detail.getByRole('group', { name: 'Company actions for Example' });
  const coverButton = detail.getByRole('button', { name: 'Cover company' });
  const avoidButton = detail.getByRole('button', { name: 'Avoid company' });
  const markApplied = detail.getByRole('button', { name: 'Mark applied' });
  const skip = detail.getByRole('button', { name: 'Skip', exact: true });
  await expect(coverButton).toBeVisible();
  await expect(avoidButton).toBeVisible();
  const skipBox = await skip.boundingBox();
  const company = await companyActions.boundingBox();
  if (!skipBox || !company)
    throw new Error('The skip button and company actions must both have a visible box.');
  expect(company.y).toBeGreaterThanOrEqual(skipBox.y + skipBox.height);
  const cover = page.waitForRequest(`**/api/jobs/${pollingJob.id}/cover-company`);
  await coverButton.press('Enter');
  try {
    expect((await cover).method()).toBe('POST');
    await expect(coverButton).toBeDisabled();
    await expect(coverButton).toHaveCSS('opacity', '0.55');
    await expect(avoidButton).toHaveCSS('opacity', '1');
    for (const button of [markApplied, skip]) {
      await expect(button).toBeDisabled();
      await expect(button).toHaveCSS('opacity', '1');
    }
  } finally {
    releaseCover();
  }
  await expect(
    page.getByRole('status').filter({ hasText: 'Added Example to companies to cover.' }),
  ).toBeVisible();
  await avoidButton.click();
  try {
    await expect(card).toHaveCount(0);
    await expect(
      page.getByRole('status').filter({ hasText: 'Jobs from Example are now hidden' }),
    ).toBeVisible();
    await expect(page.getByRole('button', { name: /Analytics Engineer.*Example/ })).toBeVisible();
  } finally {
    refresh.resolve();
  }

  await expect(page.getByRole('button', { name: /Platform Engineer.*Example LLC/ })).toHaveCount(0);

  for (const [queue, status] of [
    ['applications', 'Submitted'],
    ['skipped', 'Decided not to apply'],
  ]) {
    await test.step(`Avoid company in ${queue}`, async () => {
      const job = { ...pollingJob, status };
      await mockBrowse(page, () => [job]);
      await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
      await page.goto(`/${queue}`);
      await card.click();
      if (queue === 'applications') {
        await detail.getByText('Company', { exact: true }).click();
      }
      await expect(coverButton).toBeVisible();
      await avoidButton.click();
      await expect(detail.getByRole('status')).toContainText('Jobs from Example are now hidden');
      await expect(detail.getByLabel('Job status')).toHaveText(
        queue === 'skipped' ? 'Skipped' : status,
      );
    });
  }
});

test('a saved inbox link drops retired status filters and keeps current ones', async ({ page }) => {
  await mockMatching(page);
  const statuses: string[][] = [];
  await page.route('**/api/jobs/browse?*', (route) => {
    statuses.push(new URL(route.request().url()).searchParams.getAll('status'));
    return route.fulfill({ json: browseResponse([pollingJob]) });
  });
  await page.goto('/inbox?status=Needs+review&status=Ready+to+review&status=');
  await expect(page.getByRole('button', { name: /Data Engineer.*Example/ })).toBeVisible();
  expect(statuses.length).toBeGreaterThan(0);
  expect(statuses.every((status) => status.join() === 'Ready to review')).toBe(true);
});

test('workspace navigation only loads data shown in the destination', async ({ page }) => {
  await mockMatching(page);
  const requested: URL[] = [];
  page.on('request', (request) => requested.push(new URL(request.url())));
  const load = (path: string) =>
    page.waitForResponse((response) => new URL(response.url()).pathname === path);

  const profile = load('/api/profile');
  await page.goto('/settings');
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const workspaceNav = await nav.evaluateHandle((element) => element);
  expect((await profile).ok()).toBe(true);
  await expect(page.getByRole('complementary', { name: 'Public beta' })).toBeVisible();
  await page.waitForLoadState('networkidle');
  const preferences = Promise.all([load('/api/criteria'), load('/api/companies')]);
  await page.getByRole('link', { name: 'Search preferences', exact: true }).click();
  expect((await preferences).every((response) => response.ok())).toBe(true);
  expect(
    requested.filter((url) => url.pathname.startsWith('/api/matching')).map((url) => url.pathname),
  ).toEqual(['/api/matching']);
  await page.goBack();
  await expect(page).toHaveURL('/settings');
  await page.goForward();
  await expect(page).toHaveURL('/settings/search-preferences');
  const collapse = page.getByRole('button', { name: 'Collapse navigation' });
  const expand = page.getByRole('button', { name: 'Expand navigation' });
  await collapse.press('Enter');
  await expect(expand).toBeFocused();
  const stats = nav.getByRole('link', { name: 'Stats & Trends', exact: true });
  await stats.click();
  await expect(stats).toHaveAttribute('aria-current', 'page');
  expect(await workspaceNav.evaluate((element) => element.isConnected)).toBe(true);

  const scripts = '**/_next/static/**/*.js';
  await page.route(scripts, (route) => route.abort());
  await page.reload();
  await expect(page.locator('.app-sidebar')).toHaveCSS('width', '64px');
  await page.unroute(scripts);
  await page.reload();
  await expect(expand).toHaveAttribute('aria-expanded', 'false');
  await expand.click();
  await page.reload();
  await expect(collapse).toHaveAttribute('aria-expanded', 'true');
});

test('inbox visits refresh status without delaying selected jobs', async ({ page }) => {
  await page.clock.install();
  let job = pollingJob;
  let count = 0;
  let reads = 0;
  const firstVisit = Promise.withResolvers<void>();
  const returnVisit = Promise.withResolvers<void>();
  await page.route('**/api/matching/visit', async (route) => {
    if (count) {
      await returnVisit.promise;
      count = 2;
      await route.fulfill({ json: { visited: true } });
      return;
    }
    await firstVisit.promise;
    count = 1;
    await route.fulfill({ json: { visited: true } });
  });
  await mockMatching(page, () => {
    reads++;
    return { ...matchingStatus(false), new_since_visit: count };
  });
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));

  const details = page.getByRole('complementary', { name: 'Job details' });
  const status = page.locator('.matching-status');
  try {
    await page.goto('/inbox');
    await expect(details.getByRole('heading', { name: job.title })).toBeVisible();
    expect(reads).toBe(0);
    firstVisit.resolve();
    await expect(status).toContainText('1 new');
    expect(reads).toBe(1);

    const screenedStatus = page.waitForResponse('**/api/matching');
    await page.getByRole('link', { name: 'Screened out', exact: true }).click();
    await expect(page).toHaveURL('/screened-out');
    await screenedStatus;
    const readsBeforeReturn = reads;
    job = { ...job, title: 'Updated job title' };
    const pendingVisit = page.waitForRequest('**/api/matching/visit');
    await page.goBack();
    await expect(details.getByRole('heading', { name: job.title })).toBeVisible();
    await pendingVisit;
    expect(reads).toBe(readsBeforeReturn);
    await page.clock.fastForward(5_001);
    await expect(status).toContainText('1 new');
    const savedVisit = page.waitForResponse('**/api/matching/visit');
    returnVisit.resolve();
    expect((await savedVisit).ok()).toBe(true);
    await page.clock.fastForward(31_000);
    await expect(status).toContainText('2 new');
  } finally {
    firstVisit.resolve();
    returnVisit.resolve();
  }
});

test('things to confirm explain each unknown setting once per cause', async ({ page, baseURL }) => {
  const unknown = (criterion: string, unread_cause: string | null, state = 'unread') => ({
    criterion,
    fact: 'work_options',
    state,
    unread_cause,
    disagreement: false,
  });
  const job = {
    ...pollingJob,
    uncertainties: ['Confirm the overlap with Pacific time.'],
    unknowns: [
      unknown('residence', 'no_reader'),
      unknown('authorized', 'no_reader'),
      unknown('salary_minimum', null, 'unstated'),
    ],
  };
  await page.context().addCookies([{ name: 'rolewatch-locale', value: 'pt-BR', url: baseURL! }]);
  await mockMatching(page);
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));

  await page.goto('/inbox');
  const notes = page.getByRole('group').filter({ hasText: 'Pontos a confirmar' });
  await notes.getByText('Pontos a confirmar').click();
  await expect(notes.locator('p')).toHaveText([
    'Confirm the overlap with Pacific time.',
    'O Rolewatch não consegue ler onde a vaga contrata e a autorização de trabalho exigida neste site.',
    'A vaga não informa a remuneração.',
  ]);
});

test('a screened-out job words its reason, location and place filter in Portuguese', async ({
  page,
  baseURL,
}) => {
  const job = {
    ...pollingJob,
    outcome: 'excluded',
    screened_out: true,
    screening_criterion: 'avoid_required_duties',
    avoided_duty: 'on-call rotations',
    reason: 'The opening requires a duty you chose to rule out: on-call rotations.',
    work_location: { arrangement: 'hybrid', places: ['Lisbon', 'Porto'], posted: true },
  };
  await page.context().addCookies([{ name: 'rolewatch-locale', value: 'pt-BR', url: baseURL! }]);
  await mockMatching(page);
  await mockMetadata(page, (params) =>
    params.get('scope') === 'queues'
      ? queueMetadata({ screened_out: 1 })
      : filteredMetadata(1, { place: [{ value: 'remote|', count: 1 }] }),
  );
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));

  await page.goto('/screened-out');
  const reason = 'A vaga exige uma atividade que você descartou: on-call rotations.';
  const card = page.getByRole('button', { name: /Data Engineer.*Example/ });
  await expect(card.getByText(reason, { exact: true })).toBeVisible();
  await expect(card.getByText('Híbrido · Publicada em Lisbon / Porto')).toBeVisible();
  const detail = page.getByRole('complementary', { name: 'Detalhes da vaga' });
  await expect(detail.getByText(reason, { exact: true })).toBeVisible();
  await page.locator('.more-filters > summary').click();
  await page.locator('.job-facet > summary[aria-label="Localização"]').click();
  await expect(page.getByLabel('Remoto · Local não confirmado')).toBeVisible();
});

test('switching jobs locks the previous details and leaves a failed load for Retry', async ({
  page,
}) => {
  const nextJob = { ...pollingJob, id: 'next-job', title: 'Analytics Engineer' };
  const reply = Promise.withResolvers<void>();
  let requests = 0;
  await page.clock.install();
  await mockMatching(page, () => matchingStatus(true));
  await mockBrowse(page, () => [pollingJob, nextJob]);
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: pollingJob }));
  await page.route(`**/api/jobs/${nextJob.id}`, async (route) => {
    if (++requests === 1) {
      await reply.promise;
      await route.fulfill({ status: 503, json: { detail: 'Unable to load this job' } });
    } else {
      await route.fulfill({ json: nextJob });
    }
  });
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('heading', { name: pollingJob.title })).toBeVisible();

  try {
    await page.getByRole('button', { name: new RegExp(nextJob.title) }).click();
    await expect(detail.getByRole('status')).toHaveText(`Loading ${nextJob.title}…`);
    const previous = detail.locator('[inert]');
    await expect(previous.getByText(pollingJob.title, { exact: true })).toBeVisible();
  } finally {
    reply.resolve();
  }

  await expect(detail.getByRole('alert')).toContainText('Unable to load this job');
  await page.clock.fastForward(4000);
  await expect(detail.getByRole('alert')).toContainText('Unable to load this job');
  expect(requests).toBe(1);
  await detail.getByRole('button', { name: 'Retry' }).click();
  await expect(detail.getByRole('heading', { name: nextJob.title })).toBeVisible();
  await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeEnabled();
  expect(requests).toBe(2);
});

test('asks about reusable experience only in the job details', async ({ page }) => {
  const job = { ...pollingJob, outcome: 'needs_review' };
  const question = {
    experience: 'maintaining production APIs',
    quote: 'Production APIs are required.',
  };
  let answered = false;
  const matchingRefreshStarted = Promise.withResolvers<void>();
  const releaseMatching = Promise.withResolvers<void>();
  await page.route('**/api/matching/visit', (route) => route.fulfill({ json: {} }));
  await page.route('**/api/matching', async (route) => {
    if (answered) {
      matchingRefreshStarted.resolve();
      await releaseMatching.promise;
    }
    await route.fulfill({ json: matchingStatus(false) });
  });
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill({ json: { ...job, profile_question: answered ? null : question } }),
  );
  await page.route(`**/api/jobs/${job.id}/review`, (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ decision: 'no', version: job.version });
    answered = true;
    return route.fulfill({ json: { queued: true } });
  });

  await page.goto('/inbox');
  const card = page.getByRole('button', { name: /Data Engineer/ });
  await expect(card).toContainText('Needs review');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const prompt = detail.getByRole('group', {
    name: 'Do you have experience with maintaining production APIs?',
  });
  await expect(prompt).toBeVisible();
  try {
    await prompt.getByRole('button', { name: 'No', exact: true }).click();
    await matchingRefreshStarted.promise;
    await expect(detail.getByText('Profile updated')).toBeVisible();
    await expect(prompt).toHaveCount(0);
    await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeEnabled();
  } finally {
    releaseMatching.resolve();
  }
});

test('a job being checked again says its result is the previous one', async ({ page }) => {
  const job = { ...pollingJob, previous_assessment: true };
  await mockMatching(page, () => matchingStatus(true));
  await mockBrowse(page, () => [job]);
  await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  await page.goto('/inbox');
  await expect(
    page.getByText('This is the previous screening result.', { exact: false }),
  ).toBeVisible();
});

test('the inbox popover describes coverage of the shared index', async ({ page }) => {
  await mockBrowse(page, () => []);
  await mockMatching(page, () => ({
    ...matchingStatus(false),
    index: {
      refreshed_at: '2026-11-24T12:00:00Z',
      open_jobs: 2_100_000,
      sources: 10_000,
    },
  }));

  await page.goto('/inbox');
  await page.locator('.matching-status summary').click();
  await expect(
    page.getByText(
      'The shared job index has 2,100,000 open jobs. The last crawl attempted 10,000 sources.',
    ),
  ).toBeVisible();
  await expect(page.getByText(/Job boards last read Nov 24, 2026/)).toBeVisible();
});

test('reassessment completion refreshes the inbox during an earlier poll', async ({ page }) => {
  await page.clock.install();
  let complete = false;
  let revision = '0';
  let holdNextBrowse = false;
  const browseStarted = Promise.withResolvers<void>();
  const releaseBrowse = Promise.withResolvers<void>();
  const match = { ...pollingJob, outcome: 'plausible', reason: 'Reassessment complete' };
  await mockMatching(page, () => matchingStatus(!complete, revision));
  await page.route('**/api/jobs/browse?*', async (route) => {
    const json = browseResponse(complete ? [match] : [], false, revision);
    if (holdNextBrowse) {
      holdNextBrowse = false;
      browseStarted.resolve();
      await releaseBrowse.promise;
    }
    await route.fulfill({ json });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) =>
    route.fulfill({
      json: complete ? match : { ...pollingJob, outcome: 'queued' },
    }),
  );

  await page.goto('/inbox');
  await expect(page.getByRole('heading', { name: 'No jobs to review yet' })).toBeVisible();
  await expect(page.getByText('Checking new jobs', { exact: true })).toBeVisible();

  try {
    holdNextBrowse = true;
    revision = '1';
    const activeSummary = page.waitForResponse('**/api/matching');
    await page.clock.fastForward(4000);
    await browseStarted.promise;
    await (await activeSummary).finished();

    complete = true;
    revision = '2';
    await page.clock.fastForward(4000);
    await expect(page.getByText('Checking new jobs', { exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
    const detail = page.getByRole('complementary', { name: 'Job details' });
    await expect(detail.getByText('Reassessment complete', { exact: true })).toBeVisible();
  } finally {
    releaseBrowse.resolve();
  }
});

for (const mobile of [false, true]) {
  test(`a removed selected job loses its actions${mobile ? ' @mobile' : ''}`, async ({ page }) => {
    await page.clock.install();
    let revision = '0';
    let missing = false;
    const next = { ...pollingJob, id: 'next-job', title: 'Analytics Engineer' };
    await mockMatching(page, () => matchingStatus(true, revision));
    await mockBrowse(
      page,
      () => (revision === '0' ? [pollingJob, next] : [next]),
      () => revision,
    );
    await page.route(`**/api/jobs/${pollingJob.id}`, (route) =>
      missing
        ? route.fulfill({ status: 404, json: { detail: 'Job not found' } })
        : route.fulfill({ json: pollingJob }),
    );
    await page.route(`**/api/jobs/${next.id}`, (route) => route.fulfill({ json: next }));

    await page.goto('/inbox');
    const card = page.getByRole('button', { name: new RegExp(pollingJob.title) });
    const detail = page.getByRole('complementary', { name: 'Job details' });
    if (mobile) await card.click();
    await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeEnabled();
    revision = '1';
    await page.clock.fastForward(4_000);
    await expect(card).toHaveCount(0);
    await expect(detail.getByRole('heading', { name: pollingJob.title })).toBeVisible();

    const search = page.getByRole('searchbox', { name: 'Search titles or companies' });
    if (!mobile) await search.fill('Ana');
    missing = true;
    revision = '2';
    await page.clock.fastForward(4_000);
    await expect(detail.getByRole('heading', { name: pollingJob.title })).toHaveCount(0);
    if (mobile) {
      await expect(page.getByRole('region', { name: 'Job inbox' })).toBeFocused();
      await expect(detail).toHaveCount(0);
    } else {
      await expect(detail.getByRole('heading', { name: next.title })).toBeVisible();
      await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeEnabled();
      await expect(search).toBeFocused();
    }
  });
}

test('a missing alternate restores focus in the surviving job detail @mobile', async ({ page }) => {
  await page.clock.install();
  let revision = '0';
  const alternate = { ...pollingJob, id: 'alternate', title: 'Data Engineer II' };
  const original = {
    ...pollingJob,
    alternate_postings: [{ id: alternate.id, title: alternate.title, location: 'Managua' }],
  };
  await mockMatching(page, () => matchingStatus(true, revision));
  await mockBrowse(
    page,
    () => [pollingJob],
    () => revision,
  );
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) =>
    route.fulfill({ json: revision === '0' ? original : pollingJob }),
  );
  await page.route(`**/api/jobs/${alternate.id}`, (route) =>
    revision === '0'
      ? route.fulfill({ json: alternate })
      : route.fulfill({ status: 404, json: { detail: 'Job not found' } }),
  );
  await page.goto('/inbox');
  await page.getByRole('button', { name: /Data Engineer/ }).click();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await chooseOption(
    detail.getByRole('combobox', { name: 'Job posting' }),
    'Data Engineer II (Managua)',
  );
  await expect(detail.getByRole('heading', { name: alternate.title, exact: true })).toBeVisible();
  await detail.getByRole('button', { name: 'Skip', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Skip this role?' })).toBeVisible();
  revision = '1';
  await page.clock.fastForward(4_000);
  await expect(detail.getByRole('heading', { name: pollingJob.title, exact: true })).toBeVisible();
  await expect(detail.getByRole('button', { name: 'Mark applied' })).toBeEnabled();
  await expect(detail).toBeFocused();
});

test('sidebar totals settle after a burst of matching revisions', async ({ page }) => {
  await page.clock.install();
  let busy = true;
  let revision = '0';
  let queueRequests = 0;
  const releaseCount = Promise.withResolvers<void>();
  const sidebarInbox = page.getByRole('link', { name: /^Job inbox/ });
  await mockMatching(page, () => matchingStatus(busy, revision));
  await mockBrowse(
    page,
    () => (revision === '0' ? [] : [pollingJob]),
    () => revision,
  );
  await mockMetadata(page, async (params) => {
    if (params.get('scope') === 'filtered') return filteredMetadata();
    if (++queueRequests === 2) {
      await releaseCount.promise;
      return queueMetadata();
    }
    return queueMetadata({ review: revision === '0' ? 0 : 1 });
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, (route) => route.fulfill({ json: pollingJob }));
  await page.goto('/inbox');
  await expect(page.getByText('Checking new jobs', { exact: true })).toBeVisible();
  await expect.poll(() => queueRequests).toBe(1);

  for (const next of ['1', '2', '3']) {
    revision = next;
    const browse = page.waitForResponse('**/api/jobs/browse?*');
    await page.clock.runFor(4000);
    await browse;
  }
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  expect(queueRequests).toBe(1);

  try {
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
    await expect.poll(() => queueRequests).toBe(2);
    // Settlement keeps the same revision but must replace the in-flight count.
    busy = false;
    await page.clock.runFor(4000);
    await expect(sidebarInbox).toHaveAccessibleName('Job inbox 1');
    expect(queueRequests).toBe(3);
  } finally {
    releaseCount.resolve();
  }
});

test('inbox pages load independently of counts and details during polling', async ({ page }) => {
  await page.clock.install();
  const cards = Promise.withResolvers<void>();
  const lastJob: typeof pollingJob = {
    ...pollingJob,
    id: 'last-inbox-job',
    title: 'Analytics Engineer',
    salary: 'The base salary range for this position is $120K-$150K/yr; base pay may vary.',
    pay: { minimum: 120000, maximum: 150000, currency: 'USD', period: 'annual' },
  };
  const jobs = [
    pollingJob,
    ...Array.from({ length: 9 }, (_, index) => ({
      ...pollingJob,
      id: `job-${index}`,
      title: `Backend Engineer ${index}`,
    })),
    lastJob,
  ];
  const extras = Promise.withResolvers<void>();
  let browseRequests = 0;
  let metadataRequests = 0;
  const scopes = new Set<string>();
  await mockMatching(page, () => matchingStatus(true));
  await page.route('**/api/jobs/browse?*', async (route) => {
    const params = new URL(route.request().url()).searchParams;
    const offset = Number(params.get('offset'));
    const end = offset + Number(params.get('limit'));
    browseRequests++;
    await cards.promise;
    await route.fulfill({ json: browseResponse(jobs.slice(offset, end), end < jobs.length) });
  });
  await mockMetadata(page, async (params) => {
    const scope = params.get('scope') ?? '';
    scopes.add(scope);
    metadataRequests++;
    await extras.promise;
    return scope === 'queues' ? queueMetadata({ review: 11 }) : filteredMetadata(11);
  });
  await page.route(`**/api/jobs/${pollingJob.id}`, async (route) => {
    await extras.promise;
    await route.fulfill({ json: pollingJob });
  });
  await page.route(`**/api/jobs/${lastJob.id}`, (route) => route.fulfill({ json: lastJob }));

  try {
    await page.goto('/inbox');
    await expect(page.getByText('Checking new jobs', { exact: true })).toBeVisible();
    await expect.poll(() => [...scopes].sort()).toEqual(['filtered', 'queues']);
    const initialBrowseRequests = browseRequests;
    const initialMetadataRequests = metadataRequests;
    await page.clock.fastForward(4000);
    cards.resolve();
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
    expect(browseRequests).toBe(initialBrowseRequests);
    const inbox = page
      .getByRole('navigation', { name: 'Workspace' })
      .getByRole('link', { name: /Job inbox/ });
    await expect(inbox).toHaveText('Job inbox');
    await expect(page.getByRole('button', { name: 'Next', exact: true })).toBeEnabled();
    await expect(page.getByText('Loading job details…')).toBeVisible();

    extras.resolve();
    await expect(inbox).toHaveAccessibleName('Job inbox 11');
    await expect(page.getByText('11 roles', { exact: true })).toBeVisible();
    await expect(
      page
        .getByRole('complementary', { name: 'Job details' })
        .getByRole('heading', { name: 'Data Engineer' }),
    ).toBeVisible();
    await page.clock.fastForward(4000);
    expect(browseRequests).toBe(initialBrowseRequests);
    expect(metadataRequests).toBe(initialMetadataRequests);

    await page.getByRole('button', { name: 'Next', exact: true }).click();
    await expect(page.getByRole('button', { name: /Analytics Engineer/ })).toBeVisible();
    await expect(page.getByText('Page 2 of 2', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Next', exact: true })).toBeDisabled();
    const lastCard = page.getByRole('button', { name: /Analytics Engineer/ });
    await expect(lastCard.getByText('$120–150K/yr', { exact: true })).toBeVisible();
    const detail = page.getByRole('complementary', { name: 'Job details' });
    await detail.getByText('Location and compensation', { exact: true }).click();
    await expect(detail.getByText(lastJob.salary!)).toBeVisible();

    await page.getByRole('combobox', { name: 'Per page' }).click();
    await page.getByRole('option', { name: '25', exact: true }).click();
    await expect(page.getByRole('button', { name: /Engineer/ })).toHaveCount(11);
    await expect(page.getByRole('navigation', { name: 'Job pages' })).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole('button', { name: /Engineer/ })).toHaveCount(11);
  } finally {
    cards.resolve();
    extras.resolve();
  }
});

test('an inbox that never matched names the setting that screened out most jobs', async ({
  page,
}) => {
  let everMatched = false;
  await mockMatching(page);
  await mockBrowse(page, () => []);
  await page.route('**/api/matching/screen-outs', (route) =>
    route.fulfill({
      json: {
        ever_matched: everMatched,
        checked: 2000,
        criterion: 'authorized',
        screened_out: 1412,
      },
    }),
  );
  await page.goto('/inbox');
  const empty = page.getByRole('region', { name: 'No matches yet' });
  await expect(empty).toContainText(
    'Rolewatch checked the 2,000 open jobs that best fit your preferences and none passed.',
  );
  await expect(empty).toContainText(
    'Most jobs hire only in countries where you aren’t authorized to work (1,412 of 2,000).',
  );
  await expect(empty.getByRole('link', { name: 'Edit countries' })).toHaveAttribute(
    'href',
    '/settings/search-preferences#where-you-can-work',
  );
  await expect(empty.getByRole('link', { name: 'See screened-out jobs' })).toHaveAttribute(
    'href',
    '/screened-out',
  );
  // Once jobs have reached the inbox, an empty one means the user reviewed them all.
  everMatched = true;
  await page.reload();
  await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(empty).toHaveCount(0);
});

test('Screened out receives new results during an active search', async ({ page }) => {
  await page.clock.install();
  let watching = false;
  let screened = false;
  await mockMatching(page, () => matchingStatus(watching, screened ? '1' : '0'));
  await mockBrowse(
    page,
    () => (screened ? [{ ...pollingJob, screened_out: true, outcome: 'excluded' }] : []),
    () => (screened ? '1' : '0'),
  );

  await mockMetadata(page, (params) =>
    params.get('scope') === 'queues'
      ? queueMetadata({ screened_out: Number(screened) })
      : filteredMetadata(Number(screened)),
  );
  const screenedOutLink = page.getByRole('link', { name: /^Screened out/ });
  await page.goto('/inbox');
  await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  watching = true;
  const summary = page.waitForResponse('**/api/matching', { timeout: 5000 });
  await page.getByRole('link', { name: 'Screened out' }).click();
  await expect(page.getByRole('heading', { name: 'No screened-out jobs' })).toBeVisible();
  await (await summary).finished();
  screened = true;
  await page.clock.runFor(4000);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  await expect(screenedOutLink).toHaveAccessibleName('Screened out');
  await page.getByRole('link', { name: /^Applications/ }).click();
  await expect(page).toHaveURL('/applications');
  await expect(screenedOutLink).toHaveAccessibleName('Screened out 1');
});

test('focusing the inbox refreshes an application changed elsewhere', async ({ page }) => {
  let submitted = false;
  const job = { ...pollingJob, outcome: 'plausible' };
  await mockMatching(page);
  await mockBrowse(page, () => (submitted ? [] : [job]));
  await mockMetadata(page, (params) => {
    const review = submitted ? 0 : 1;
    return params.get('scope') === 'queues' ? queueMetadata({ review }) : filteredMetadata(review);
  });
  await page.route(`**/api/jobs/${job.id}`, (route) =>
    route.fulfill({
      json: { ...job, status: submitted ? 'Submitted' : job.status },
    }),
  );
  await page.goto('/inbox');
  const detail = page.getByRole('complementary', { name: 'Job details' });
  const status = page.getByRole('combobox', { name: 'Job status' });
  await expect(page.getByRole('button', { name: 'Mark applied' })).toBeVisible();
  await expect(status).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Job inbox 1' })).toBeVisible();
  await expect(page.getByText('1 role', { exact: true })).toBeVisible();
  submitted = true;
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await expect(detail.getByText('Submitted', { exact: true })).toBeVisible();
  await expect(status).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Data Engineer/ })).toHaveCount(0);
  await expect(page.getByRole('link', { name: /^Job inbox/ })).toHaveText('Job inbox');
  await expect(page.getByRole('heading', { name: 'You’re all caught up' })).toBeVisible();
  await expect(page.getByText('0 roles', { exact: true })).toBeHidden();
});

test('Escape closes the innermost filter menu and restores focus', async ({ page }) => {
  await mockJobWithVerdicts(page);
  await page.goto('/inbox');
  const filters = page.locator('.more-filters > summary');
  const title = page.locator('.filter-options .job-facet > summary[aria-label="Title"]');
  await filters.press('Enter');
  await expect(title).toBeVisible();
  const eligibility = page.getByRole('combobox', { name: 'Work eligibility' });
  await eligibility.press('Space');
  await expect(page.getByRole('listbox', { name: 'Work eligibility' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('listbox')).toBeHidden();
  await expect(eligibility).toBeFocused();
  await title.press('Enter');
  const search = page.getByRole('searchbox', { name: 'Search title options' });
  await search.focus();
  await search.press('Escape');
  await expect(title).toBeFocused();
  await expect(search).toBeHidden();
  await title.press('Escape');
  await expect(filters).toBeFocused();
  await expect(title).toBeHidden();
});

test('the title facet recovers after metadata fails and keeps cached options', async ({ page }) => {
  await mockJobWithVerdicts(page);
  const firstResponse = Promise.withResolvers<void>();
  let metadataUnavailable = true;
  const metadataError = 'Inbox metadata unavailable';
  await page.route('**/api/jobs/metadata?scope=filtered&*', async (route) => {
    await firstResponse.promise;
    if (metadataUnavailable) {
      return route.fulfill({ status: 503, json: { detail: metadataError } });
    }
    return route.fulfill({
      json: filteredMetadata(1, { title: [{ value: 'Declined', count: 1 }] }),
    });
  });

  await page.goto('/inbox');
  const filters = page.locator('.more-filters > summary');
  const title = page.getByLabel('Title', { exact: true });
  const facetStatus = page.locator('.job-facet[open]').getByRole('status');
  const alert = page.getByRole('alert').filter({ hasText: metadataError });
  await filters.click();
  await title.click();
  await expect(facetStatus).toHaveText('Loading options…');
  firstResponse.resolve();
  await expect(facetStatus).toHaveText('Could not load options');

  metadataUnavailable = false;
  await alert.getByRole('button', { name: 'Refresh' }).click();
  await expect(alert).toBeHidden();
  await filters.click();
  await page.getByLabel('Location', { exact: true }).click();
  await expect(facetStatus).toHaveText('No options');
  await title.click();
  await page.getByRole('searchbox', { name: 'Search title options' }).fill('Declined');
  const option = page.getByRole('checkbox', { name: 'Declined 1', exact: true });
  await expect(option).toBeVisible();

  metadataUnavailable = true;
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await expect(alert).toBeVisible();
  metadataUnavailable = false;
  await option.click();
  await expect(page).toHaveURL(/[?&]title=Declined(?:&|$)/);
});

test('the themed sort menu changes only when another option is picked @themed-select', async ({
  page,
}) => {
  await mockJobWithVerdicts(page);
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.goto('/inbox');
  const sort = page.getByRole('combobox', { name: 'Sort' });
  const menu = page.getByRole('listbox', { name: 'Sort' });
  const recommended = menu.getByRole('option', { name: 'Recommended', selected: true });
  const recent = menu.getByRole('option', { name: 'Recent' });
  await sort.click();
  await expect(menu.getByRole('option')).toHaveText(['Recommended', 'Recent']);
  await expect(menu).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await expect(recommended).toHaveCSS('background-color', 'rgb(232, 243, 236)');
  await recent.hover();
  await expect(recent).toHaveCSS('outline-style', 'none');
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect(menu).toHaveCSS('background-color', 'rgb(24, 25, 29)');
  await expect(recommended).toHaveCSS('background-color', 'rgb(34, 56, 46)');

  await recommended.click();
  await expect(menu).toBeHidden();
  await expect(page).toHaveURL('/inbox');

  await sort.press('Space');
  await expect(recommended).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(recent).toBeFocused();
  await expect(recent).toHaveCSS('outline-style', 'solid');
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL('/inbox?sort=newest');
});

test('status choices stay visible while counts refresh and can be cleared by keyboard', async ({
  page,
}) => {
  await mockJobWithVerdicts(page);
  const refresh = Promise.withResolvers<void>();
  await page.route('**/api/jobs/metadata?scope=filtered&*', async (route) => {
    if (new URL(route.request().url()).searchParams.has('status')) await refresh.promise;
    await route.fulfill({
      json: filteredMetadata(1, {
        status: [
          { value: 'Not applied yet', count: 1 },
          { value: 'Submitted', count: 1 },
          { value: 'Closed', count: 0 },
        ],
      }),
    });
  });
  await page.goto('/inbox');
  const sort = page.getByRole('combobox', { name: 'Sort' });
  await chooseOption(sort, 'Recent');
  const filters = page.locator('.more-filters > summary');
  const trigger = page.locator('.job-facet > summary').filter({ hasText: 'Status' });
  await expect(trigger).toBeHidden();
  await filters.press('Enter');
  await trigger.press('Enter');
  const notApplied = page.getByRole('checkbox', { name: /Not applied yet/ });
  const submitted = page.getByRole('checkbox', { name: /Submitted/ });
  await expect(submitted).toHaveAccessibleName('Submitted 1');
  await expect(page.getByRole('checkbox', { name: 'Closed', exact: true })).toBeDisabled();
  try {
    await notApplied.press('Space');
    await expect(trigger).toHaveAccessibleName('Status, 1 selected');
    await expect(filters).toHaveAccessibleName('Filters, 1 selected');
    await expect(notApplied).toBeChecked();
    await expect(notApplied).toBeFocused();
    await expect(submitted).toBeVisible();
  } finally {
    refresh.resolve();
  }

  await page.getByRole('button', { name: 'Clear status filter' }).press('Enter');
  await expect(notApplied).not.toBeChecked();
  await expect(trigger).toBeFocused();
  await notApplied.press('Space');
  await page.getByRole('link', { name: 'Clear filters' }).press('Enter');
  await expect(page).toHaveURL('/inbox?sort=newest');
  await expect(sort).toHaveText('Recent');
  await expect(page.getByRole('searchbox', { name: 'Search titles or companies' })).toBeFocused();
});

for (const [status, destination] of [
  [401, '/sign-in'],
  [423, '/sign-in?problem=blocked'],
] as const) {
  test(`a ${status} answer sends the inbox to sign-in instead of offering a retry`, async ({
    page,
  }) => {
    await mockMatching(page);
    await page.route('**/api/jobs/browse?*', (route) =>
      route.fulfill({ status, json: { detail: 'Retry cannot fix this.' } }),
    );
    await page.goto('/inbox');
    await expect(page).toHaveURL(destination);
  });
}
