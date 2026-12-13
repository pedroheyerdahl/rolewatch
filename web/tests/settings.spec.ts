import { expect, test, type Route } from '@playwright/test';
import { chooseOption } from './choose-option';
import { mockMetadata, filteredMetadata, queueMetadata } from './responses.mjs';

test('saves and reloads pay, work arrangements, seniority levels, and required duties', async ({
  page,
}) => {
  let saved: Record<string, unknown> | undefined;
  const saveStarted = Promise.withResolvers<void>();
  const releaseSave = Promise.withResolvers<void>();
  const refreshStarted = Promise.withResolvers<void>();
  const releaseRefresh = Promise.withResolvers<void>();
  await mockMetadata(page, async (params) => {
    if (saved) {
      refreshStarted.resolve();
      await releaseRefresh.promise;
    }
    return params.get('scope') === 'queues' ? queueMetadata() : filteredMetadata();
  });
  await page.route('**/api/criteria', async (route) => {
    if (route.request().method() === 'PUT') {
      saveStarted.resolve();
      await releaseSave.promise;
      saved = route.request().postDataJSON();
      return route.fulfill({ json: saved });
    }
    if (saved) return route.fulfill({ json: saved });
    const response = await route.fetch();
    return route.fulfill({
      json: {
        ...(await response.json()),
        skills: ['Build products'],
        residence: 'PT',
        pay_period: 'annual',
        pay_currency: null,
        salary_minimum: null,
        work_arrangements: [],
      },
    });
  });
  await page.goto('/settings/search-preferences');
  const levels = page.getByRole('group', { name: 'Seniority level' });
  const senior = levels.getByRole('checkbox', { name: 'Senior', exact: true });
  const staff = levels.getByRole('checkbox', { name: 'Staff / Principal' });
  await senior.check();
  await staff.check();
  await page.getByRole('checkbox', { name: 'Remote', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Hybrid', exact: true }).check();
  const requiredDuty = page.getByRole('textbox', { name: 'Add Required duties to rule out' });
  await requiredDuty.fill('on-call');
  await requiredDuty.press('Enter');
  const minimum = page.getByLabel('Minimum pay', { exact: true });
  const paySlider = page.getByRole('slider', { name: 'Adjust minimum pay' });
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(minimum).toHaveValue('');
  await save.press('Enter');
  await saveStarted.promise;
  try {
    await expect(page.getByRole('checkbox', { name: 'Remote', exact: true })).toBeDisabled();
    await expect(page.getByRole('combobox', { name: 'Pay currency' })).toBeDisabled();
    await expect(page.getByRole('combobox', { name: 'Pay period' })).toBeDisabled();
    await expect(minimum).toBeDisabled();
    await expect(paySlider).toBeDisabled();
  } finally {
    releaseSave.resolve();
  }
  await refreshStarted.promise;
  try {
    await expect(page.getByText('Search preferences saved.')).toBeVisible();
    await expect(save).toBeEnabled();
  } finally {
    releaseRefresh.resolve();
  }
  expect(saved?.work_arrangements).toEqual(['remote', 'hybrid']);
  expect(saved?.target_levels).toEqual(['senior', 'staff_principal']);
  expect(saved?.avoid_required_duties).toEqual(['on-call']);
  expect(saved?.pay_currency).toBeNull();
  expect(saved?.salary_minimum).toBeNull();

  saved = { ...saved, salary_minimum: 120000 };
  await page.reload();
  await expect(senior).toBeChecked();
  await expect(staff).toBeChecked();
  await expect(
    page.getByRole('button', { name: 'Remove on-call from Required duties to rule out' }),
  ).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Remote', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Hybrid', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'On-site', exact: true })).not.toBeChecked();
  await minimum.fill('108.005');
  await save.click();
  await expect(minimum).toBeFocused();
  await expect(minimum).toHaveAttribute('aria-invalid', 'true');
  expect(saved?.salary_minimum).toBe(120000);
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.evaluate(() => navigator.clipboard.writeText('$108,005'));
  await minimum.selectText();
  await minimum.press('ControlOrMeta+v');
  await expect(minimum).toHaveValue('$108,005');
  await chooseOption(page.getByRole('combobox', { name: 'Pay currency' }), /^USD /);
  await expect(minimum).not.toHaveAttribute('aria-invalid');
  await chooseOption(page.getByRole('combobox', { name: 'Pay currency' }), /^VND /);
  await chooseOption(page.getByRole('combobox', { name: 'Pay period' }), 'Per month');
  await expect(minimum).toHaveValue('9000');
  await save.click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await expect.poll(() => saved?.pay_period).toBe('monthly');
  expect(saved?.salary_minimum).toBe(108005);

  await minimum.clear();
  await minimum.pressSequentially('15,000,000');
  await page.getByRole('checkbox', { name: 'On-site', exact: true }).check();
  await senior.uncheck();
  await staff.uncheck();
  await save.click();
  await expect.poll(() => saved?.salary_minimum).toBe(180000000);
  expect(saved?.pay_currency).toBe('VND');
  expect(saved?.work_arrangements).toEqual(['remote', 'hybrid', 'onsite']);
  expect(saved?.target_levels).toEqual([]);
  await page.reload();
  await expect(minimum).toHaveValue('15000000');
  await expect(paySlider).toHaveValue('15000000');
  await paySlider.press('ArrowLeft');
  await expect(paySlider).toHaveAttribute('max', '15000000');
  await paySlider.press('Home');
  await chooseOption(page.getByRole('combobox', { name: 'Pay currency' }), /^USD /);
  await expect(paySlider).toHaveAttribute('max', '33500');
  await minimum.fill('15000000');
  await chooseOption(page.getByRole('combobox', { name: 'Pay period' }), 'Per year');
  await expect(minimum).toHaveValue('180000000');
  await minimum.clear();
  await expect(paySlider).toHaveAttribute('aria-valuetext', 'No minimum');
  await save.click();
  await expect.poll(() => saved?.salary_minimum).toBeNull();
});

test('suggested targets remain editable drafts until preferences are saved', async ({ page }) => {
  let saves = 0;
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/criteria', async (route) => {
    if (route.request().method() === 'PUT') {
      saves += 1;
      saved = route.request().postDataJSON();
      return route.fulfill({ json: saved });
    }
    const response = await route.fetch();
    const criteria = await response.json();
    return route.fulfill({
      json: {
        ...criteria,
        residence: 'BR',
        salary_minimum: 85000,
        titles: ['Staff Data Engineer', 'Principal Data Engineer', 'Senior Applied AI Engineer'],
        skills: ['Existing work'],
        avoid: ['Sales'],
      },
    });
  });
  const { promise: pendingSuggestions, resolve: releaseSuggestions } =
    Promise.withResolvers<void>();
  await page.route('**/api/profile/work-suggestions', async (route) => {
    await pendingSuggestions;
    return route.fulfill({ json: { titles: ['Suggested title'], work: ['Suggested work'] } });
  });
  await page.goto('/settings/search-preferences');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  await expect(tabs.getByRole('link')).toHaveText(['Profile', 'Search preferences']);
  await expect(tabs.getByRole('link', { name: 'Search preferences' })).toHaveAttribute(
    'aria-current',
    'page',
  );
  await expect(page.getByRole('heading', { name: 'Companies to cover' })).toBeVisible();
  const addButtons = page.locator('.preferences-tag-grid .add-input > button');
  await expect(addButtons).toHaveCount(4);
  const rows = await addButtons.evaluateAll((buttons) =>
    buttons.map((button) => button.getBoundingClientRect().y),
  );
  expect(rows[0]).toBeLessThan(rows[1]);
  expect(rows[1]).toBeLessThan(rows[2]);
  expect(rows[2]).toBeLessThan(rows[3]);
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(page.getByRole('region', { name: 'Companies to avoid' })).toBeVisible();
  expect(
    await save.evaluate((button) =>
      ['cover-heading', 'avoid-heading'].every(
        (id) =>
          (document.getElementById(id)?.compareDocumentPosition(button) ?? 0) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ),
    ),
  ).toBe(true);
  await page.getByRole('button', { name: 'Suggest search targets' }).click();
  try {
    await expect(page.getByLabel('Add Role titles')).toBeDisabled();
    await expect(page.getByLabel('Add Target responsibilities')).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Generating…' })).toHaveCSS('opacity', '0.55');
    await expect(save).toBeDisabled();
    await expect(save).toHaveCSS('opacity', '1');
  } finally {
    releaseSuggestions();
  }
  await expect(
    page.getByRole('button', { name: 'Remove Suggested title from Role titles' }),
  ).toBeVisible();
  await expect(page.getByRole('button', { name: 'Remove Sales from Work to avoid' })).toBeVisible();
  expect(saves).toBe(0);
  await page
    .getByRole('button', { name: 'Remove Suggested work from Target responsibilities' })
    .click();
  await page.getByLabel('Add Target responsibilities').fill('Reviewed work');
  await page.getByLabel('Add Target responsibilities').press('Enter');
  await save.click();
  await expect.poll(() => saves).toBe(1);
  expect(saved?.skills).toEqual(['Reviewed work']);
  expect(saved?.avoid).toEqual(['Sales']);
});

test('search preferences edit and reload authorization and location controls', async ({ page }) => {
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/criteria', async (route) => {
    if (route.request().method() === 'PUT') saved = route.request().postDataJSON();
    return saved ? route.fulfill({ json: saved }) : route.continue();
  });
  await page.goto('/settings/search-preferences');
  await chooseOption(page.getByRole('combobox', { name: 'Country of residence' }), 'Brazil');
  const country = page.getByRole('combobox', { name: 'Choose an authorized country' });
  for (const name of ['Canada', 'United Kingdom']) {
    await page.getByRole('button', { name: 'Add country' }).click();
    await chooseOption(country, name);
  }
  const locations = page.locator('.location-picker summary');
  await expect(locations).toHaveText('Any headquarters');
  await locations.press('Enter');
  const locationSearch = page.getByLabel('Search countries or regions');
  const regions = page.getByRole('group', { name: 'Regions', exact: true });
  const subregions = page.getByRole('group', { name: 'Subregions', exact: true });
  await expect(page.getByRole('checkbox', { name: 'Afghanistan', exact: true })).toHaveCount(0);
  await expect(regions.getByRole('checkbox', { name: 'Antarctica', exact: true })).toHaveCount(0);
  await locationSearch.fill('Antarctica');
  await expect(page.getByText('No matching countries or regions.')).toBeVisible();
  await locationSearch.fill('UK');
  await page.getByRole('checkbox', { name: 'United Kingdom', exact: true }).check();
  await locationSearch.fill('Europe');
  await regions.getByText('Europe', { exact: true }).click();
  await expect(regions.getByRole('checkbox', { name: 'Europe', exact: true })).toBeChecked();
  await locationSearch.fill('Northern America');
  await subregions.getByRole('checkbox', { name: 'Northern America', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Full-time', exact: true }).check();
  await page.getByRole('checkbox', { name: 'Part-time', exact: true }).check();
  await chooseOption(
    page.getByRole('combobox', { name: 'Exclude job postings written in' }),
    'Portuguese',
  );
  await page
    .getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' })
    .check();
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Remove Canada authorization' })).toBeVisible();
  await expect(
    page.getByRole('button', { name: 'Remove United Kingdom authorization' }),
  ).toBeVisible();
  await expect(locations).toHaveText('United Kingdom, Europe, Northern America');
  await expect(page.getByRole('checkbox', { name: 'Full-time', exact: true })).toBeChecked();
  await expect(
    page.getByRole('button', { name: 'Remove Portuguese language exclusion' }),
  ).toBeVisible();
  await expect(
    page.getByRole('checkbox', { name: 'Hide jobs requiring local payroll in my country' }),
  ).toBeChecked();
  await locations.click();
  await page.getByRole('button', { name: 'Clear locations' }).click();
  await expect(locations).toHaveText('Any headquarters');

  await page.locator('.account-menu > summary').click();
  await page.locator('.account-language > summary').click();
  await page.getByRole('button', { name: 'Español', exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
  await locations.click();
  await page.getByLabel('Buscar países o regiones').fill('América del Sur');
  await page.getByRole('checkbox', { name: 'América del Sur', exact: true }).check();
  await expect(locations).toHaveText('América del Sur');
});

test('profile adds a skill and retries a failed skill gap save before removing it', async ({
  page,
}) => {
  let profile = { facts: [], languages: [], missing_skills: [] };
  await page.route('**/api/profile', (route) => {
    if (route.request().method() === 'PUT') profile = route.request().postDataJSON();
    return route.fulfill({ json: profile });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/settings');
  const skill = page.getByLabel('Add a skill', { exact: true });
  await skill.fill('TypeScript');
  await skill.press('Enter');
  const savedSkill = page.getByRole('button', { name: 'Remove TypeScript', exact: true });
  await expect(savedSkill).toBeVisible();
  await expect(skill).toBeFocused();

  const releaseSave = Promise.withResolvers<void>();
  const failSave = async (route: Route) => {
    if (route.request().method() !== 'PUT') return route.fallback();
    await releaseSave.promise;
    return route.fulfill({ status: 503, json: { detail: 'Profile save failed' } });
  };
  await page.route('**/api/profile', failSave);
  const missingSkill = page.getByLabel('Add a missing skill');
  const addSkill = page.getByRole('button', { name: 'Add skill', exact: true });
  const addMissing = page.getByRole('button', { name: 'Add missing skill', exact: true });
  await skill.fill('Rust');
  await missingSkill.fill('COBOL');
  await addMissing.scrollIntoViewIfNeeded();
  const buttonBounds = await addMissing.boundingBox();
  await addMissing.click();
  try {
    const adding = page.getByRole('button', { name: 'Adding…', exact: true });
    await expect(adding).toBeDisabled();
    expect(await adding.boundingBox()).toEqual(buttonBounds);
    await expect(addSkill).toBeDisabled();
    await expect(addSkill).toHaveCSS('opacity', '1');
  } finally {
    releaseSave.resolve();
  }
  await expect(missingSkill.locator('xpath=ancestor::form').getByRole('alert')).toHaveText(
    'Profile save failed',
  );
  await expect(missingSkill).toHaveValue('COBOL');
  await expect(addSkill).toBeEnabled();
  await page.unroute('**/api/profile', failSave);
  await addMissing.click();
  const savedGap = page.getByRole('button', { name: 'Remove missing skill COBOL' });
  await expect(savedGap.locator('..')).toHaveText(/^COBOL\s*×$/);
  await expect(missingSkill).toHaveValue('');
  await expect(skill).toHaveValue('Rust');
  await page.reload();
  await expect(savedSkill).toBeVisible();
  const removal = Promise.withResolvers<void>();
  await page.route('**/api/profile', async (route) => {
    if (route.request().method() === 'PUT') await removal.promise;
    await route.fallback();
  });
  try {
    await savedGap.click();
    await expect(savedGap).toHaveCSS('opacity', '0.55');
    for (const button of [savedSkill, page.getByRole('button', { name: 'Save profile' })]) {
      await expect(button).toBeDisabled();
      await expect(button).toHaveCSS('opacity', '1');
    }
  } finally {
    removal.resolve();
  }
  await expect(savedGap).toHaveCount(0);
});

test('covers and blocks companies from search preferences', async ({ page, request }) => {
  const releaseCover = Promise.withResolvers<void>();
  await page.route('**/api/companies/cover', async (route) => {
    await releaseCover.promise;
    await route.continue();
  });
  await page.goto('/settings/search-preferences');
  const sibling = { name: 'Second Hiring Fixture', covered: true };
  await request.put('/api/companies/cover', {
    data: { ...sibling, url: 'https://jobs.lever.co/second-hiring-fixture' },
    failOnStatusCode: true,
  });
  try {
    const name = page.getByLabel('Company name');
    await name.fill('Example Hiring Fixture');
    await name.press('Enter');
    try {
      await expect(name).not.toBeEditable();
      await expect(name).toBeFocused();
    } finally {
      releaseCover.resolve();
    }
    const company = page.getByRole('listitem').filter({ hasText: 'Example Hiring Fixture' });
    await expect(company).toContainText('Looking for their careers page');
    await expect(name).toBeFocused();
    const blockedCompany = page.getByLabel('Company to avoid');
    await blockedCompany.fill('Example Blocked Fixture');
    await blockedCompany.press('Enter');
    await expect(
      page.getByRole('button', { name: 'Stop avoiding example blocked fixture' }),
    ).toBeVisible();
    await expect(blockedCompany).toBeFocused();
    await page.reload();
    await expect(
      page.getByRole('button', { name: 'Stop avoiding example blocked fixture' }),
    ).toBeVisible();
    const removal = Promise.withResolvers<void>();
    await page.route('**/api/companies/cover', async (route) => {
      await removal.promise;
      await route.continue();
    });
    const remove = page.getByRole('button', { name: 'Stop covering Example Hiring Fixture' });
    const otherRemove = page.getByRole('button', { name: 'Stop covering Second Hiring Fixture' });
    try {
      await remove.click();
      await expect(remove).toHaveCSS('opacity', '0.55');
      await expect(otherRemove).toBeDisabled();
      await expect(otherRemove).toHaveCSS('opacity', '1');
    } finally {
      removal.resolve();
    }
    await expect(remove).toHaveCount(0);
    await expect(otherRemove).toBeEnabled();
  } finally {
    for (const name of ['Second Hiring Fixture', 'Example Hiring Fixture'])
      await request.put('/api/companies/cover', { data: { name, covered: false } });
    await request.put('/api/companies/block', {
      data: { name: 'Example Blocked Fixture', blocked: false },
    });
  }
});

test('companies to cover show how far each is covered and ask for a careers page', async ({
  page,
}) => {
  const company = (name: string, state: string, open_jobs = 0, inbox_jobs = 0) => ({
    name,
    state,
    open_jobs,
    inbox_jobs,
  });
  let cover = [
    company('Loft', 'not_found'),
    company('Mercado Livre', 'covered', 212),
    company('Nubank', 'covered', 64, 3),
    company('Stone', 'looking'),
  ];
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/companies', (route) => route.fulfill({ json: { cover, blocked: [] } }));
  await page.route('**/api/companies/cover', (route) => {
    saved = route.request().postDataJSON();
    cover = [company('Loft', 'covered'), ...cover.slice(1)];
    return route.fulfill({ json: { name: 'Loft', covered: true } });
  });
  await page.goto('/settings/search-preferences');
  const rows = page.getByRole('region', { name: 'Companies to cover' }).getByRole('listitem');
  await expect(rows).toHaveText([
    /Loft.*Couldn’t find a careers page Rolewatch can read\./,
    /Mercado Livre.*Covered · 212 open jobs, none match yet/,
    /Nubank.*Covered · 64 open jobs, 3 in your inbox/,
    /Stone.*Looking for their careers page/,
  ]);
  const careersPage = rows.first().getByRole('textbox', { name: 'Loft careers page URL' });
  await careersPage.fill('https://jobs.lever.co/loft');
  await rows.first().getByRole('button', { name: 'Use this page' }).click();
  await expect(rows.first()).toContainText('Covered · 0 open jobs, none match yet');
  expect(saved).toEqual({ name: 'Loft', url: 'https://jobs.lever.co/loft', covered: true });
});

test('search preferences retry their own data and keep feedback and drafts local', async ({
  page,
}) => {
  let loads = 0;
  let unavailable = true;
  await page.route('**/api/criteria', (route) => {
    if (route.request().method() === 'PUT')
      return route.fulfill({ json: route.request().postDataJSON() });
    loads += 1;
    if (unavailable)
      return route.fulfill({
        status: 503,
        json: { detail: 'Search preferences temporarily unavailable.' },
      });
    return route.continue();
  });
  await page.goto('/settings/search-preferences');
  const tabs = page.getByRole('navigation', { name: 'Settings' });
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(
    page.getByRole('alert').filter({ hasText: 'Search preferences temporarily unavailable.' }),
  ).toBeVisible();
  const failedLoads = loads;
  unavailable = false;
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(save).toBeVisible({ timeout: 5000 });
  expect(loads).toBe(failedLoads + 1);
  await chooseOption(page.getByRole('combobox', { name: 'Country of residence' }), 'Portugal');
  await page.getByLabel('Minimum pay', { exact: true }).fill('100000');
  await save.click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  await tabs.getByRole('link', { name: 'Profile' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeHidden();
  await tabs.getByRole('link', { name: 'Search preferences' }).click();
  await page.getByLabel('Add Role titles').fill('Draft title');
  await page.getByLabel('Add Role titles').press('Enter');
  await page.getByRole('link', { name: 'Stats & Trends' }).click();
  await expect(page).toHaveURL('/stats');
  await page.goBack();
  await expect(page).toHaveURL('/settings/search-preferences');
  await expect(
    page.getByRole('button', { name: 'Remove Draft title from Role titles' }),
  ).toBeVisible();
});
