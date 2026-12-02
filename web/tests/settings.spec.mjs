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
  await expect(country).toHaveCount(0);
  for (const code of ['CA', 'GB']) {
    await page.getByRole('button', { name: 'Add country' }).click();
    await country.selectOption(code);
    await expect(page.getByRole('button', { name: `Remove ${code} authorization` })).toBeVisible();
  }
  await page.locator('.location-picker summary').press('Enter');
  const locationSearch = page.getByLabel('Search countries or regions');
  const regions = page.getByRole('group', { name: 'Regions', exact: true });
  const subregions = page.getByRole('group', { name: 'Subregions', exact: true });
  await expect(regions.getByRole('checkbox')).toHaveCount(6);
  await expect(regions.getByRole('checkbox', { name: 'Americas', exact: true })).toBeVisible();
  await expect(subregions.getByRole('checkbox', { name: 'South America', exact: true })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Latin America', exact: true })).toHaveCount(0);
  await expect(page.getByRole('checkbox', { name: 'Europe, Middle East and Africa', exact: true })).toHaveCount(0);
  await locationSearch.fill('Brazil');
  await page.getByRole('checkbox', { name: 'Brazil', exact: true }).check();
  await locationSearch.fill('Europe');
  await regions.getByRole('checkbox', { name: 'Europe', exact: true }).check();
  await locationSearch.fill('Northern America');
  await subregions.getByRole('checkbox', { name: 'Northern America', exact: true }).check();
  await page.getByLabel('How to use these locations').selectOption('exclude');
  await page.getByRole('checkbox', { name: 'Full-time', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Part-time', exact: true }).check();
  await page.getByLabel('Exclude job postings written in').selectOption('pt');
  await page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' }).check();
  const work = page.getByLabel('Add Target responsibilities');
  await work.fill('Own data platforms');
  await work.press('Enter');
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Remove CA authorization' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove GB authorization' })).toBeVisible();
  await expect(page.locator('.location-picker summary')).toHaveText('Brazil, Europe, Northern America');
  await expect(page.getByLabel('How to use these locations')).toHaveValue('exclude');
  await expect(page.getByRole('checkbox', { name: 'Full-time', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Part-time', exact: true })).toBeChecked();
  await expect(page.getByRole('button', { name: 'Remove Portuguese language exclusion' })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' })).toBeChecked();
  await page.locator('.location-picker summary').click();
  await page.getByRole('button', { name: 'Anywhere', exact: true }).click();
  await expect(page.locator('.location-picker summary')).toHaveText('Anywhere');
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
