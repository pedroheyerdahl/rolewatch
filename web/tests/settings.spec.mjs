import { expect, test } from '@playwright/test';

test('suggested targets remain editable drafts until preferences are saved', async ({ page }) => {
  let saves = 0;
  let saved;
  await page.route('**/api/criteria', async route => {
    if (route.request().method() === 'PUT') {
      saves += 1;
      saved = route.request().postDataJSON();
      return route.fulfill({ json: saved });
    }
    const response = await route.fetch();
    const criteria = await response.json();
    return route.fulfill({ json: { ...criteria, titles: ['Existing title'], skills: ['Existing work'], avoid: ['Sales'] } });
  });
  let releaseSuggestions;
  const pendingSuggestions = new Promise(resolve => { releaseSuggestions = resolve; });
  await page.route('**/api/profile/work-suggestions', async route => {
    await pendingSuggestions;
    return route.fulfill({ json: { titles: ['Suggested title'], work: ['Suggested work'] } });
  });
  await page.goto('/?view=companies');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link')).toHaveText(['Profile', 'Search preferences', 'Schedule']);
  await expect(tabs.getByRole('link', { name: 'Search preferences' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('heading', { name: 'Companies to watch' })).toBeVisible();
  await page.getByRole('button', { name: 'Suggest search targets' }).click();
  try {
    await expect(page.getByLabel('Add Role titles')).toBeDisabled();
    await expect(page.getByLabel('Add Target responsibilities')).toBeDisabled();
  } finally {
    releaseSuggestions();
  }
  await expect(page.getByRole('button', { name: 'Remove Suggested title from Role titles' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove Sales from Work to avoid' })).toBeVisible();
  expect(saves).toBe(0);
  await page.getByRole('button', { name: 'Remove Suggested work from Target responsibilities' }).click();
  await page.getByLabel('Add Target responsibilities').fill('Reviewed work');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect.poll(() => saves).toBe(1);
  expect(saved.skills).toEqual(['Reviewed work']);
  expect(saved.avoid).toEqual(['Sales']);
});

test('search preferences edit and reload authorization and location controls', async ({ page }) => {
  let saved;
  await page.route('**/api/criteria', async route => {
    if (route.request().method() === 'PUT') saved = route.request().postDataJSON();
    return saved ? route.fulfill({ json: saved }) : route.continue();
  });
  await page.goto('/?view=criteria');
  const country = page.getByRole('combobox', { name: 'Choose an authorized country' });
  const minimumPay = page.getByLabel('Minimum · USD');
  const minimumBefore = Number(await minimumPay.inputValue());
  await page.getByRole('slider', { name: 'Adjust minimum pay' }).press('ArrowRight');
  await expect(minimumPay).toHaveValue(String(minimumBefore + 1000));
  for (const code of ['CA', 'GB']) {
    await page.getByRole('button', { name: 'Add country' }).click();
    await country.selectOption(code);
  }
  const headquarters = page.getByRole('region', { name: 'Employer headquarters' });
  const search = headquarters.getByRole('searchbox');
  const chooseLocations = headquarters.getByRole('button', { name: 'Choose locations' });
  await expect(headquarters.getByText('Any headquarters')).toBeVisible();
  await expect(search).toBeHidden();
  await chooseLocations.press('Enter');
  await expect(search).toBeFocused();
  await expect(headquarters.getByRole('checkbox', { name: 'Afghanistan', exact: true })).toHaveCount(0);
  await headquarters.getByRole('checkbox', { name: 'Europe', exact: true }).check();
  await search.fill('Northern America');
  await headquarters.getByRole('checkbox', { name: 'Northern America', exact: true }).check();
  await search.fill('UK');
  await headquarters.getByRole('checkbox', { name: 'United Kingdom', exact: true }).check();
  await search.press('Escape');
  await expect(search).toBeHidden();
  await expect(chooseLocations).toBeFocused();
  await page.getByRole('checkbox', { name: 'Full-time', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Part-time', exact: true }).check();
  await page.getByLabel('Exclude job postings written in').selectOption('pt');
  await page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' }).check();
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  expect(saved.employer_locations).toEqual(['EUROPE', 'NORTHERN_AMERICA', 'GB']);
  await page.reload();
  await expect(page.getByRole('button', { name: 'Remove CA authorization' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove GB authorization' })).toBeVisible();
  await expect(headquarters.getByRole('button', { name: 'Remove Europe', exact: true })).toBeVisible();
  await expect(headquarters.getByRole('button', { name: 'Remove Northern America', exact: true })).toBeVisible();
  await expect(headquarters.getByRole('button', { name: 'Remove United Kingdom', exact: true })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Full-time', exact: true })).toBeChecked();
  await expect(page.getByRole('button', { name: 'Remove Portuguese language exclusion' })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' })).toBeChecked();
  for (const name of ['Europe', 'Northern America', 'United Kingdom']) {
    await headquarters.getByRole('button', { name: `Remove ${name}`, exact: true }).press('Enter');
  }
  await expect(chooseLocations).toBeFocused();
  await expect(headquarters.getByText('Any headquarters')).toBeVisible();
});

test('profile adds skills and removes a skill gap', async ({ page }) => {
  await page.goto('/?view=profile');
  await page.getByLabel('Add a skill', { exact: true }).fill('TypeScript');
  await page.getByRole('button', { name: 'Add skill', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Remove TypeScript', exact: true })).toBeVisible();
  await page.getByLabel('Add a missing skill').fill('COBOL');
  await page.getByRole('button', { name: 'Add missing skill' }).click();
  const missingSkill = page.getByRole('button', { name: 'Remove missing skill COBOL' });
  await expect(missingSkill.locator('..')).toHaveText(/^COBOL\s*×$/);
  await missingSkill.click();
  await expect(missingSkill).toHaveCount(0);
});

test('watches and blocks companies from search preferences', async ({ page, request }) => {
  await page.goto('/?view=criteria');
  try {
    await page.getByLabel('Company name').fill('Example Hiring Fixture');
    await page.getByLabel('Careers or job URL').fill('https://jobs.lever.co/example-hiring-fixture');
    await page.getByRole('button', { name: 'Watch company' }).click();
    await expect(page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' })).toBeVisible();
    await page.getByLabel('Company to block').fill('Example Blocked Fixture');
    await page.getByRole('button', { name: 'Block company' }).click();
    await expect(page.getByRole('button', { name: 'Unblock example blocked fixture' })).toBeVisible();
    await page.reload();
    await expect(page.getByRole('button', { name: 'Unblock example blocked fixture' })).toBeVisible();
    await page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' }).click();
    await expect(page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' })).toHaveCount(0);
  } finally {
    await request.put('/api/companies/block', { data: { name: 'Example Blocked Fixture', blocked: false } });
  }
});

test('search preferences retry their own data and keep feedback and drafts local', async ({ page }) => {
  let loads = 0;
  let unavailable = true;
  await page.route('**/api/criteria', route => {
    if (route.request().method() === 'PUT') return route.fulfill({ json: route.request().postDataJSON() });
    loads += 1;
    if (unavailable) return route.fulfill({ status: 503, json: { detail: 'Search preferences temporarily unavailable.' } });
    return route.continue();
  });
  await page.goto('/?view=criteria');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(page.getByRole('alert').filter({ hasText: 'Search preferences temporarily unavailable.' })).toBeVisible();
  const failedLoads = loads;
  unavailable = false;
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(save).toBeVisible({ timeout: 5000 });
  expect(loads).toBe(failedLoads + 1);
  await save.click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await tabs.getByRole('link', { name: 'Profile' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeHidden();
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await page.getByLabel('Add Role titles').fill('Draft title');
  await page.getByLabel('Add Role titles').press('Enter');
  await tabs.getByRole('link', { name: 'Profile' }).click();
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await expect(page.getByRole('button', { name: 'Remove Draft title from Role titles' })).toBeVisible();
});
