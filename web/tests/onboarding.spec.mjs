import { expect, test } from '@playwright/test';
import { browseResponse, runSummary } from './responses.mjs';

async function mockOnboarding(page, saved = false) {
  let phase = null;
  let dismissed = false;
  await page.route('**/api/jobs/browse?*', route => route.fulfill({ json: browseResponse([]) }));
  await page.route('**/api/runs/latest*', route => {
    const summary = runSummary(phase === 'queued');
    return route.fulfill({ json: {
      ...summary,
      onboarding: { brief_saved: saved, has_evidence: saved, search_completed: phase === 'ready',
        hidden: dismissed || phase === 'ready' },
      latest_search: phase ? { ...summary.latest, phase } : null,
    } });
  });
  await page.route('**/api/runs', route => {
    expect(route.request().postDataJSON()).toEqual({ kind: 'search' });
    phase = 'queued';
    return route.fulfill({ json: { id: 'first-search' } });
  });
  await page.route('**/api/onboarding/dismiss', route => {
    dismissed = true;
    return route.fulfill({ json: { hidden: true } });
  });
  return next => { phase = next; };
}

test('links an incomplete checklist to profile and search preferences', async ({ page }) => {
  await mockOnboarding(page);
  await page.goto('/');
  const checklist = page.getByRole('region', { name: 'Get started' });
  await expect(checklist.getByRole('link', { name: 'Review search preferences' })).toHaveAttribute('href', '/?view=criteria&onboarding=1');
  await expect(checklist.getByRole('button', { name: 'Run first search' })).toBeDisabled();
  await checklist.getByRole('link', { name: 'Open profile builder' }).click();
  await expect(page).toHaveURL(/view=profile&onboarding=1/);
});

test('shows a first search in progress, a retry, and an empty result', async ({ page }) => {
  const setPhase = await mockOnboarding(page, true);
  await page.goto('/');
  const checklist = page.getByRole('region', { name: 'Get started' });
  const search = checklist.getByRole('button', { name: 'Run first search' });
  await search.click();
  await expect(checklist.getByRole('button', { name: 'Search in progress', exact: true })).toBeDisabled();
  await expect(checklist).toBeVisible();
  setPhase('error');
  await page.reload();
  await expect(page.getByText('The latest search failed.')).toBeVisible();
  await expect(search).toBeEnabled();
  await expect(checklist).toBeVisible();
  await checklist.getByRole('button', { name: 'Dismiss checklist' }).click();
  await page.reload();
  await expect(page.getByText('The latest search failed.')).toBeVisible();
  await expect(checklist).toHaveCount(0);
  setPhase('ready');
  await page.reload();
  await expect(page.getByText('The latest search finished with no roles to review.')).toBeVisible();
  await expect(checklist).toHaveCount(0);
});

test('lets the user clear filters from an empty inbox', async ({ page }) => {
  await mockOnboarding(page);
  await page.goto('/?q=filtered');
  const empty = page.getByRole('heading', { name: 'No jobs match these filters' }).locator('..');
  await empty.getByRole('link', { name: 'Clear filters' }).click();
  await expect(page).not.toHaveURL(/q=filtered/);
});

test('saving reviewed preferences returns to the onboarding inbox', async ({ page }) => {
  await mockOnboarding(page);
  await page.route('**/api/criteria', route => {
    if (route.request().method() !== 'PUT') return route.continue();
    const criteria = route.request().postDataJSON();
    expect(criteria.skills).toContain('Build retrieval services');
    return route.fulfill({ json: criteria });
  });
  await page.goto('/');
  await page.getByRole('link', { name: 'Review search preferences' }).click();
  await expect(page).toHaveURL(/view=criteria&onboarding=1/);
  await page.getByLabel('Add Target responsibilities').fill('Build retrieval services');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await expect(page.getByRole('region', { name: 'Get started' })).toBeVisible();
});
