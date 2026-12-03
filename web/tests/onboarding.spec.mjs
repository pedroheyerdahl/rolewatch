import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, runSummary } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: emptyMetadata }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([]) }));
});

test('guides a phone user from résumé import through their first search', { tag: '@mobile' }, async ({ page }) => {
  let briefSaved = false;
  let queued = false;
  let profile = { facts: [], languages: [] };
  await page.route('**/api/profile', route => route.fulfill({ json: profile }));
  await page.route('**/api/profile/resume/preview', route => route.fulfill({ json: {
    filename: 'resume.txt', skills: ['Python'], languages: [], work_history: [],
    work_source_quotes: {}, education: [], certifications: [], unassigned_candidates: [],
  } }));
  await page.route('**/api/profile/resume', route => {
    profile = { ...profile, facts: [{ id: 'skill-python', text: 'Skill: Python' }], resume: { filename: 'resume.txt' } };
    return route.fulfill({ json: profile });
  });
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: {
    watching: queued, latest_search: queued ? { ...runSummary(true).latest, phase: 'queued' } : null,
    onboarding: { brief_saved: briefSaved, has_evidence: profile.facts.length > 0, search_completed: false, hidden: false },
  } }));
  await page.route('**/api/criteria', route => {
    if (route.request().method() !== 'PUT') return route.continue();
    briefSaved = true;
    return route.fulfill({ json: route.request().postDataJSON() });
  });
  await page.route('**/api/runs', route => {
    expect(route.request().postDataJSON()).toEqual({ kind: 'search' });
    queued = true;
    return route.fulfill({ json: { id: 'first-search' } });
  });

  await page.goto('/');
  const checklist = page.getByRole('region', { name: 'Get started' });
  await expect(checklist.getByRole('button', { name: 'Run first search' })).toBeDisabled();
  await checklist.getByRole('link', { name: 'Open profile builder' }).click();
  await page.getByLabel('Choose résumé').setInputFiles({
    name: 'resume.txt', mimeType: 'text/plain', buffer: Buffer.from('Built data pipelines in Python.'),
  });
  await page.getByRole('button', { name: 'Autofill profile' }).click();
  await page.getByRole('button', { name: 'Save to profile' }).click();
  const next = page.getByRole('link', { name: 'Review search preferences' });
  await expect(next).toBeInViewport();
  await next.click();
  await page.getByLabel('Add Target responsibilities').fill('Build retrieval services');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await page.getByLabel('Country of residence').selectOption('PT');
  await page.getByLabel('Minimum · USD').fill('60000');
  await page.getByRole('button', { name: 'Save and continue' }).click();
  const firstSearch = checklist.getByRole('button', { name: 'Run first search' });
  await expect(checklist.locator('[aria-current="step"]')).toContainText('Find roles to review');
  await expect(firstSearch).toBeInViewport();
  await firstSearch.press('Enter');
  await expect(checklist.getByRole('button', { name: 'Search in progress' })).toBeDisabled();
  await expect(checklist.getByRole('link', { name: 'View search progress' })).toHaveAttribute('href', '/?view=runs');
});

test('clears filters when the inbox has no matches', async ({ page }) => {
  await page.goto('/?q=filtered');
  const empty = page.getByRole('heading', { name: 'No jobs match these filters' }).locator('..');
  await empty.getByRole('link', { name: 'Clear filters' }).click();
  await expect(page).not.toHaveURL(/q=filtered/);
});
