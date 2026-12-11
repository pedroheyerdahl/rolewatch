import { expect, test } from '@playwright/test';
import type { MatchingStatus } from '../lib/types';
import { chooseOption } from './choose-option';
import {
  mockBrowse,
  mockMatching,
  browseResponse,
  emptyMetadata,
  pollingJob,
  matchingStatus,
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
    await mockMatching(page, () => {
      const status = matchingStatus(phase === 'queued', phase === 'ready' ? '1' : '0');
      return {
        ...status,
        latest_pass: phase && {
          ...status.latest_pass,
          total: 40,
          checked: phase === 'queued' ? 12 : 40,
        },
        onboarding: {
          brief_saved: briefSaved,
          has_evidence: profile.facts.length > 0,
          search_completed: phase === 'ready',
          hidden: phase === 'ready',
        },
      };
    });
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
      // Saving preferences starts matching on the server.
      phase = 'queued';
      return route.fulfill({ json: brief });
    });
    await page.goto('/inbox');
    const checklist = page.getByRole('region', { name: 'Find your first roles' });
    const banner = page.getByRole('complementary', { name: 'Public beta' });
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
    await expect(checklist.locator('[aria-current="step"]')).toContainText('First matches');
    await expect(
      checklist.getByRole('heading', { name: 'Finding your first matches' }),
    ).toBeVisible();
    await expect(checklist.getByText('12 of 40 checked', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: /Run (first )?search/ })).toHaveCount(0);
    await expect(banner).toHaveCount(0);
    phase = 'error';
    await expect(
      checklist.getByRole('heading', { name: 'Your first matches are taking longer' }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(checklist.getByText('Rolewatch tries again at the next check.')).toBeVisible();
    await expect(banner).toHaveCount(0);
    // A delayed first search waits for the next refresh, so returning to the app picks up its result.
    phase = 'ready';
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
    await expect(checklist).toHaveCount(0, { timeout: 10_000 });
    await expect(banner).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole('button', { name: /Data Engineer/ })).toBeVisible();
  },
);

test('a first search that ran out of time says when it tries again', async ({ page }) => {
  let status: MatchingStatus = matchingStatus(false);
  const nextRefresh = '2026-11-24T17:00:00Z';
  await mockMatching(page, () => ({
    ...status,
    index: {
      refreshed_at: '2026-11-24T05:00:00Z',
      next_refresh_after: nextRefresh,
      open_jobs: 1,
      sources: 1,
    },
    onboarding: { brief_saved: true, has_evidence: true, search_completed: false, hidden: false },
  }));

  await page.goto('/inbox');
  const checklist = page.getByRole('region', { name: 'Find your first roles' });
  await expect(
    checklist.getByRole('heading', { name: 'Your first matches are taking longer' }),
  ).toBeVisible();
  const time = await page.evaluate(
    (at) => new Intl.DateTimeFormat('en', { timeStyle: 'short' }).format(new Date(at)),
    nextRefresh,
  );
  await expect(checklist.getByText(`Rolewatch tries again after ${time}.`)).toBeVisible();
  await expect(page.locator('.matching-status')).toHaveCount(0);

  // A first pass that billing holds has not finished, and still waits for the next refresh.
  status = {
    ...status,
    checking: { count: 3, delay: 'billing', resumes_at: null },
    latest_pass: { ...matchingStatus(false).latest_pass, finished_at: null },
  };
  await page.reload();
  await expect(checklist.getByText(`Rolewatch tries again after ${time}.`)).toBeVisible();
  await expect(checklist.getByText(/Checking stopped for a moment on our side/)).toBeVisible();
  // A spent monthly allowance waits until the 1st, so the guide names the day.
  const monthStart = '2027-01-01T00:00:00Z';
  status = { ...status, checking: { count: 3, delay: 'monthly', resumes_at: monthStart } };
  await page.reload();
  const day = await page.evaluate(
    (at) =>
      new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeStyle: 'short' }).format(
        new Date(at),
      ),
    monthStart,
  );
  await expect(checklist.getByText(`Rolewatch tries again after ${day}.`)).toBeVisible();
});

test('clears an empty inbox and accepts a new search without a route request', async ({ page }) => {
  await mockMatching(page, () => matchingStatus(false));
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
