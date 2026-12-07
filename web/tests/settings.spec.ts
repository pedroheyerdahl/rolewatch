import { expect, test, type Route } from '@playwright/test';
import { emptyMetadata } from './responses.mjs';

test('drags both pay handles on one bar with whole-dollar labels', async ({ page }) => {
  await page.route('**/api/criteria', async (route) => {
    const response = await route.fetch();
    return route.fulfill({
      json: {
        ...(await response.json()),
        pay_period: 'annual',
        pay_currency: 'USD',
        salary_minimum: 100000,
        salary_target: 200000,
      },
    });
  });
  await page.goto('/settings/search-preferences');
  const minimum = page.getByRole('slider', { name: 'Adjust minimum pay' });
  const maximum = page.getByRole('slider', { name: 'Adjust maximum pay' });
  await minimum.scrollIntoViewIfNeeded();
  const bar = (await minimum.boundingBox())!;
  expect(await maximum.boundingBox()).toEqual(bar);
  await expect(page.getByText('$0', { exact: true })).toBeVisible();
  await expect(page.getByText('$400,000', { exact: true })).toBeVisible();

  const y = bar.y + bar.height / 2;
  const middle = bar.x + bar.width / 2;
  const drag = async (from: number, to: number) => {
    await page.mouse.move(from, y);
    await page.mouse.down();
    await page.mouse.move(to, y, { steps: 5 });
    await page.mouse.up();
  };
  await drag(bar.x + bar.width / 4, middle + bar.width / 4);
  await expect(minimum).toHaveValue('200000');
  await expect(maximum).toHaveValue('200000');
  await expect(maximum).toHaveAttribute('aria-valuemin', '200000');

  await drag(middle + 4, bar.x + bar.width - 1);
  await expect(minimum).toHaveValue('200000');
  await expect(maximum).toHaveValue('400000');
  await expect(minimum).toHaveAttribute('aria-valuemax', '400000');
});

test('saves and reloads pay, work arrangements, seniority levels, and required duties', async ({
  page,
}) => {
  let saved: Record<string, unknown> | undefined;
  const saveStarted = Promise.withResolvers<void>();
  const releaseSave = Promise.withResolvers<void>();
  const refreshStarted = Promise.withResolvers<void>();
  const releaseRefresh = Promise.withResolvers<void>();
  await page.route('**/api/jobs/metadata?*', async (route) => {
    if (saved) {
      refreshStarted.resolve();
      await releaseRefresh.promise;
    }
    await route.fulfill({ json: emptyMetadata });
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
        salary_target: null,
        work_arrangements: [],
        target_levels: undefined,
        avoid_required_duties: undefined,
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
  const minimumSlider = page.getByRole('slider', { name: 'Adjust minimum pay' });
  const maximumSlider = page.getByRole('slider', { name: 'Adjust maximum pay' });
  const save = page.getByRole('button', { name: 'Save search preferences' });
  await expect(minimumSlider).toHaveValue('0');
  await save.press('Enter');
  await saveStarted.promise;
  try {
    await expect(page.getByRole('checkbox', { name: 'Remote', exact: true })).toBeDisabled();
    await expect(page.getByLabel('Pay currency')).toBeDisabled();
    await expect(page.getByLabel('Pay period')).toBeDisabled();
    await expect(minimumSlider).toBeDisabled();
    await expect(maximumSlider).toBeDisabled();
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
  expect(saved?.salary_target).toBeNull();

  saved = { ...saved, salary_minimum: 108000, salary_target: 185000 };
  await page.reload();
  await expect(senior).toBeChecked();
  await expect(staff).toBeChecked();
  await expect(
    page.getByRole('button', { name: 'Remove on-call from Required duties to rule out' }),
  ).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Remote', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Hybrid', exact: true })).toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'On-site', exact: true })).not.toBeChecked();
  await page.getByLabel('Pay currency').selectOption('VND');
  await page.getByLabel('Pay period').selectOption('monthly');
  await expect(minimumSlider).toHaveAttribute('aria-valuetext', '₫9,000');
  await expect(page.getByText('About ₫15,417', { exact: true })).toBeVisible();
  await minimumSlider.press('ArrowRight');
  await expect(minimumSlider).toHaveAttribute('aria-valuetext', '₫9,001');
  await page.getByRole('checkbox', { name: 'On-site', exact: true }).check();
  await senior.uncheck();
  await staff.uncheck();
  await save.click();
  await expect.poll(() => saved?.pay_currency).toBe('VND');
  expect(saved?.salary_minimum).toBe(108012);
  expect(saved?.salary_target).toBe(185000);
  expect(saved?.pay_period).toBe('monthly');
  expect(saved?.work_arrangements).toEqual(['remote', 'hybrid', 'onsite']);
  expect(saved?.target_levels).toEqual([]);
  await page.reload();
  await expect(maximumSlider).toHaveValue('15417');
  await expect(minimumSlider).toHaveValue('9001');
  await maximumSlider.press('End');
  await expect(maximumSlider).toHaveValue('33333');
  await maximumSlider.press('Home');
  await save.click();
  await expect.poll(() => saved?.salary_target).toBe(108012);
  expect(saved?.salary_minimum).toBe(108012);

  saved = { ...saved, pay_period: 'annual', salary_minimum: 180000000, salary_target: 200000000 };
  await page.reload();
  await expect(page.getByText('180,000,000', { exact: false })).toBeVisible();
  await expect(page.getByText('200,000,000', { exact: false })).toBeVisible();
  await expect(page.getByRole('slider')).toHaveCount(0);
  await page.getByRole('checkbox', { name: 'Remote', exact: true }).uncheck();
  await save.click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  expect(saved?.salary_minimum).toBe(180000000);
  expect(saved?.salary_target).toBe(200000000);
  await page.getByRole('button', { name: 'Reset pay range' }).click();
  await expect(minimumSlider).toHaveValue('0');
  await expect(maximumSlider).toHaveValue('100000');
  await save.click();
  await expect.poll(() => saved?.salary_minimum).toBeNull();
  expect(saved?.salary_target).toBeNull();
});

test('preferred employer drafts preserve additions and removals from other saves', async ({
  page,
}) => {
  let serverEmployers = ['Acme', 'Keep'];
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/criteria', async (route) => {
    if (route.request().method() === 'PUT') {
      saved = route.request().postDataJSON();
      return route.fulfill({ json: saved });
    }
    const response = await route.fetch();
    return route.fulfill({
      json: {
        ...(await response.json()),
        residence: 'BR',
        skills: ['Build products'],
        preferred_employers: serverEmployers,
      },
    });
  });
  await page.goto('/settings/search-preferences');
  const employers = page.getByLabel('Add Preferred employers');
  await employers.fill('Beta');
  await employers.press('Enter');
  await page.getByRole('button', { name: 'Remove Keep from Preferred employers' }).click();
  serverEmployers = ['Keep', 'Fresh'];
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await expect(
    page.getByRole('button', { name: 'Remove Fresh from Preferred employers' }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Save search preferences' }).click();
  await expect(page.getByText('Search preferences saved.')).toBeVisible();
  expect(saved?.preferred_employers).toEqual(['Fresh', 'Beta']);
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
  await expect(tabs.getByRole('link')).toHaveText(['Profile', 'Search preferences', 'Schedule']);
  await expect(tabs.getByRole('link', { name: 'Search preferences' })).toHaveAttribute(
    'aria-current',
    'page',
  );
  await expect(page.getByRole('heading', { name: 'Companies to watch' })).toBeVisible();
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
      ['watch-heading', 'avoid-heading'].every(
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
  await page.getByLabel('Country of residence').selectOption('BR');
  const country = page.getByRole('combobox', { name: 'Choose an authorized country' });
  for (const code of ['CA', 'GB']) {
    await page.getByRole('button', { name: 'Add country' }).click();
    await country.selectOption(code);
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
  const preferredEmployer = page.getByLabel('Add Preferred employers');
  await preferredEmployer.fill('Tulip Software');
  await preferredEmployer.press('Enter');
  await page.getByLabel('Exclude job postings written in').selectOption('pt');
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
    page.getByRole('button', { name: 'Remove Tulip Software from Preferred employers' }),
  ).toBeVisible();
  expect(saved?.preferred_employers).toEqual(['Tulip Software']);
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
  await page.getByLabel('Language', { exact: true }).selectOption('es');
  await page.getByLabel('Idioma', { exact: true }).press('Escape');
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

test('watches and blocks companies from search preferences', async ({ page, request }) => {
  const releaseWatch = Promise.withResolvers<void>();
  await page.route('**/api/companies/watch', async (route) => {
    await releaseWatch.promise;
    await route.continue();
  });
  await page.goto('/settings/search-preferences');
  const sibling = await request.post('/api/companies/watch', {
    data: { name: 'Second Hiring Fixture', url: 'https://jobs.lever.co/second-hiring-fixture' },
    failOnStatusCode: true,
  });
  const { id: siblingId } = await sibling.json();
  try {
    await page.getByLabel('Company name').fill('Example Hiring Fixture');
    const careersUrl = page.getByLabel('Careers or job URL');
    await careersUrl.fill('https://jobs.lever.co/example-hiring-fixture');
    await careersUrl.press('Enter');
    try {
      await expect(page.getByLabel('Company name')).not.toBeEditable();
      await expect(careersUrl).not.toBeEditable();
      await expect(careersUrl).toBeFocused();
    } finally {
      releaseWatch.resolve();
    }
    await expect(
      page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' }),
    ).toBeVisible();
    await expect(careersUrl).toBeFocused();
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
    await page.route('**/api/sources/*', async (route) => {
      await removal.promise;
      await route.continue();
    });
    const remove = page.getByRole('button', { name: 'Stop watching Example Hiring Fixture' });
    const otherRemove = page.getByRole('button', { name: 'Stop watching Second Hiring Fixture' });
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
    await request.delete(`/api/sources/${siblingId}`);
    await request.put('/api/companies/block', {
      data: { name: 'Example Blocked Fixture', blocked: false },
    });
  }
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
  await page.getByLabel('Country of residence').selectOption('PT');
  await page.getByRole('slider', { name: 'Adjust minimum pay' }).press('ArrowRight');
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
