import { expect, test } from '@playwright/test';
import { browseResponse, emptyMetadata, runSummary } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', route => route.fulfill({ json: emptyMetadata }));
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([]) }));
});

test('opens search preferences from the checklist and returns after saving', async ({ page }) => {
  await page.route('**/api/runs/latest*', route => route.fulfill({ json: { watching: false, onboarding: {
    brief_saved: false, has_evidence: false, search_completed: false, hidden: false,
  } } }));
  await page.route('**/api/criteria', route => route.request().method() === 'PUT'
    ? route.fulfill({ json: route.request().postDataJSON() }) : route.continue());

  await page.goto('/');
  const checklist = page.getByRole('region', { name: 'Get started' });
  await expect(checklist.getByRole('link', { name: 'Open profile builder' })).toHaveAttribute('href', '/?view=profile&onboarding=1');
  await expect(checklist.getByRole('button', { name: 'Run first search' })).toBeDisabled();
  await checklist.getByRole('link', { name: 'Review search preferences' }).click();
  await page.getByLabel('Add Target responsibilities').fill('Build retrieval services');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await expect(page.getByLabel('Country of residence')).toHaveValue('');
  await expect(page.getByLabel('Minimum · USD')).toHaveValue('');
  await page.getByLabel('Country of residence').selectOption('PT');
  await page.getByLabel('Minimum · USD').fill('60000');
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await expect(checklist).toBeVisible();
});

test('starts a first search from the checklist', async ({ page }) => {
  let queued = false;
  await page.route('**/api/runs/latest*', route => {
    const { latest } = runSummary(queued);
    return route.fulfill({ json: { watching: queued, latest_search: queued ? { ...latest, phase: 'queued' } : null,
      onboarding: { brief_saved: true, has_evidence: true, search_completed: false, hidden: false } } });
  });
  await page.route('**/api/runs', route => {
    expect(route.request().postDataJSON()).toEqual({ kind: 'search' });
    queued = true;
    return route.fulfill({ json: { id: 'first-search' } });
  });
  await page.goto('/');
  const checklist = page.getByRole('region', { name: 'Get started' });
  await checklist.getByRole('button', { name: 'Run first search' }).click();
  await expect(checklist.getByRole('button', { name: 'Search in progress' })).toBeDisabled();
});

test('clears filters when the inbox has no matches', async ({ page }) => {
  await page.goto('/?q=filtered');
  const empty = page.getByRole('heading', { name: 'No jobs match these filters' }).locator('..');
  await empty.getByRole('link', { name: 'Clear filters' }).click();
  await expect(page).not.toHaveURL(/q=filtered/);
});
