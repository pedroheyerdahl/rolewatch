import { expect, test, type Route } from '@playwright/test';
import { chooseOption } from './choose-option';
import {
  mockBrowse,
  mockLatestRun,
  browseResponse,
  emptyMetadata,
  pollingJob,
  runSummary,
} from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
  await mockBrowse(page, () => []);
});

test(
  'guides a phone user from résumé import through their first search',
  { tag: '@mobile' },
  async ({ page }) => {
    let briefSaved = false;
    let phase: 'queued' | 'ready' | 'error' | null = null;
    let profile: {
      facts: { id: string; text: string }[];
      languages: string[];
      resume?: { filename: string };
    } = { facts: [], languages: [] };
    await page.route('**/api/jobs/browse?*', (route) =>
      route.fulfill({
        json: browseResponse(
          phase === 'ready' ? [{ ...pollingJob, outcome: 'plausible' }] : [],
          false,
          phase === 'ready' ? '1' : '0',
        ),
      }),
    );
    await page.route('**/api/profile', (route) => route.fulfill({ json: profile }));
    await page.route('**/api/profile/resume/preview', (route) =>
      route.fulfill({
        json: {
          filename: 'resume.txt',
          skills: ['Python'],
          languages: [],
          work_history: [],
          work_source_quotes: {},
          education: [],
          certifications: [],
        },
      }),
    );
    await page.route('**/api/profile/resume', (route) => {
      profile = {
        ...profile,
        facts: [{ id: 'skill-python', text: 'Skill: Python' }],
        resume: { filename: 'resume.txt' },
      };
      return route.fulfill({ json: profile });
    });
    await page.route('**/api/runs/latest*', (route) =>
      route.fulfill({
        json: {
          ...runSummary(phase === 'queued', phase === 'ready' ? '1' : '0'),
          full_search_completed: phase === 'ready',
          search_running: ['queued', 'collecting', 'screening'].includes(phase ?? ''),
          latest_search: phase ? { ...runSummary(phase === 'queued').latest_search, phase } : null,
          onboarding: {
            brief_saved: briefSaved,
            has_evidence: profile.facts.length > 0,
            search_completed: phase === 'ready',
            hidden: phase === 'ready',
          },
        },
      }),
    );
    await page.route('**/api/criteria', (route) => {
      if (route.request().method() !== 'PUT')
        return route.fulfill({
          json: {
            titles: [],
            skills: [],
            avoid: [],
            avoid_required_duties: [],
            target_levels: [],
            preferred_employers: [],
            residence: null,
            authorized: [],
            employer_locations: [],
            employment_types: [],
            excluded_posting_languages: [],
            exclude_local_payroll: false,
            pay_period: 'annual',
            pay_currency: null,
            salary_minimum: null,
            work_arrangements: [],
          },
        });
      const brief = route.request().postDataJSON();
      expect(brief.salary_minimum).toBeNull();
      expect(brief.pay_currency).toBeNull();
      expect(brief.work_arrangements).toEqual(['hybrid']);
      briefSaved = true;
      return route.fulfill({ json: brief });
    });
    const starting = Promise.withResolvers<void>();
    await page.route('**/api/runs', async (route) => {
      expect(route.request().postDataJSON()).toEqual({
        kind: 'search',
        timezone: expect.any(String),
      });
      await starting.promise;
      phase = 'queued';
      return route.fulfill({
        json: { ...runSummary(true).latest_search, id: 'first-search', phase },
      });
    });

    await page.goto('/inbox');
    const checklist = page.getByRole('region', { name: 'Find your first roles' });
    const banner = page.getByRole('complementary', { name: 'Public beta' });
    await expect(checklist.getByRole('button', { name: 'Run first search' })).toHaveCount(0);
    await expect(banner).toHaveCount(0);
    await checklist.getByRole('link', { name: 'Add your experience' }).click();
    await expect(page.getByRole('heading', { name: 'Add your experience' })).toBeFocused();
    await expect(page.getByRole('link', { name: 'Add a skill manually' })).toBeVisible();
    await page.getByLabel('Choose résumé').setInputFiles({
      name: 'resume.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('Built data pipelines in Python.'),
    });
    await page.getByRole('button', { name: 'Autofill profile' }).click();
    const draft = page.getByRole('region', { name: 'Résumé', exact: true });
    const lastDraftControl = draft.getByRole('button', { name: 'Add certification' });
    const cancel = draft.getByRole('button', { name: 'Cancel', exact: true });
    const save = draft.getByRole('button', { name: 'Save to profile' });
    await lastDraftControl.press('Tab');
    await expect(cancel).toBeFocused();
    await cancel.press('Tab');
    await expect(save).toBeFocused();
    await expect(save).toBeInViewport();
    await save.click();
    const next = page.getByRole('link', { name: 'Review search preferences' });
    await expect(next).toBeInViewport();
    await next.click();
    await expect(
      page.getByRole('heading', { name: 'Confirm your search preferences' }),
    ).toBeFocused();
    const residence = page.getByRole('combobox', { name: 'Country of residence' });
    await expect(residence).toHaveText('Choose a country');
    await expect(page.getByLabel('Minimum pay', { exact: true })).toHaveValue('');
    await expect(page.getByText('Maximum pay')).toHaveCount(0);
    await page.getByLabel('Add Target responsibilities').fill('Build retrieval services');
    await page.getByLabel('Add Target responsibilities').press('Enter');
    await page.getByRole('button', { name: 'Save and continue' }).click();
    await expect(residence).toBeFocused();
    const validationAnchor = await residence.evaluate((trigger) => {
      const input = trigger.closest('.preferences-countries')?.querySelector('input[required]');
      return (
        input &&
        Math.abs(input.getBoundingClientRect().top - trigger.getBoundingClientRect().bottom)
      );
    });
    expect(validationAnchor).toBeLessThan(10);
    await chooseOption(residence, 'Portugal');
    await page.getByRole('checkbox', { name: 'Hybrid', exact: true }).check();
    await page.getByRole('button', { name: 'Save and continue' }).click();
    const firstSearch = checklist.getByRole('button', { name: 'Run first search' });
    await expect(checklist.locator('[aria-current="step"]')).toContainText('First search');
    await expect(
      checklist.getByText('It will then search again weekly at this time.'),
    ).toBeVisible();
    await expect(checklist.getByRole('link', { name: 'Change schedule' })).toHaveAttribute(
      'href',
      '/settings/schedule',
    );
    await expect(firstSearch).toBeInViewport();
    await firstSearch.press('Enter');
    try {
      await expect(firstSearch).toHaveCSS('opacity', '0.55');
      const dismiss = checklist.getByRole('button', { name: 'Dismiss setup' });
      await expect(dismiss).toBeDisabled();
      await expect(dismiss).toHaveCSS('opacity', '1');
    } finally {
      starting.resolve();
    }
    await expect(
      checklist.getByRole('heading', { name: 'Your first search is running' }),
    ).toBeVisible();
    await expect(banner).toHaveCount(0);
    await expect(checklist.getByRole('link', { name: 'View search progress' })).toHaveAttribute(
      'href',
      '/runs',
    );
    phase = 'error';
    await expect(
      checklist.getByRole('heading', { name: 'Your first search couldn’t finish.' }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(banner).toHaveCount(0);
    await checklist.getByRole('button', { name: 'Run search again' }).click();
    await expect(
      checklist.getByRole('heading', { name: 'Your first search is running' }),
    ).toBeVisible();
    phase = 'ready';
    await expect(checklist).toHaveCount(0, { timeout: 10_000 });
    await expect(banner).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  },
);

test('opens controls for a paused first search from the empty inbox', async ({ page }) => {
  const summary = runSummary(true);
  const run = {
    ...summary.latest_search,
    id: 'first-search',
    kind: 'search',
    phase: 'paused',
    matches: 0,
    waiting_for_review: 0,
    pending_assessments: 1,
    source_checks: 1,
    new_versions: 1,
    source_failures: [],
  };
  await mockLatestRun(page, () => ({
    ...summary,
    latest_search: run,
    active_run_id: null,
    onboarding: { brief_saved: true, has_evidence: true, search_completed: false, hidden: false },
  }));
  let newSearches = 0;
  await page.route('**/api/runs', (route) => {
    if (route.request().method() === 'POST') newSearches++;
    return route.fulfill({ json: [run] });
  });

  const runSearch = page.getByRole('button', { name: 'Run search', exact: true });
  for (const [endpoint, loadedText] of [
    ['runs/latest', 'No jobs to review'],
    ['jobs/browse', 'Updates in progress'],
  ]) {
    const path = `**/api/${endpoint}?*`;
    const response = Promise.withResolvers<void>();
    const delay = async (route: Route) => {
      await response.promise;
      await route.fallback();
    };
    await page.route(path, delay);
    try {
      await page.goto('/inbox');
      await expect(page.getByText(loadedText, { exact: true })).toBeVisible();
      await expect(runSearch, `Run search while ${endpoint} loads`).toBeDisabled();
    } finally {
      response.resolve();
      await page.unroute(path, delay);
    }
  }

  const checklist = page.getByRole('region', { name: 'Find your first roles' });
  await expect(
    checklist.getByRole('heading', { name: 'Your first search is paused' }),
  ).toBeVisible();
  await expect(page.getByRole('button', { name: /^Run (first )?search$/ })).toHaveCount(0);
  await checklist.getByRole('link', { name: 'View Search runs' }).click();
  await expect(page).toHaveURL('/runs');
  const progress = page.getByRole('region', { name: 'Search progress' });
  await expect(progress.getByRole('button', { name: 'Resume screening' })).toBeEnabled();
  await expect(progress.getByRole('button', { name: 'Cancel run' })).toBeEnabled();
  await expect(runSearch).toBeEnabled();
  expect(newSearches).toBe(0);
});

test('clears an empty inbox and accepts a new search without a route request', async ({ page }) => {
  await mockLatestRun(page, () => runSummary(false));
  await page.route(
    (url) => url.pathname === '/inbox' && !url.searchParams.has('q'),
    (route) => route.abort(),
  );
  await page.goto('/inbox?q=filtered&sort=newest');
  const empty = page.getByRole('heading', { name: 'No jobs match these filters' }).locator('..');
  const search = page.getByRole('searchbox', { name: 'Search titles or companies' });
  await empty.getByRole('link', { name: 'Clear filters' }).click();
  await expect(page).toHaveURL('/inbox?sort=newest');
  await expect(search).toHaveValue('');
  await expect(search).toBeFocused();
  await search.fill('engineer');
  await search.press('Enter');
  await expect(page).toHaveURL('/inbox?sort=newest&q=engineer');
});
