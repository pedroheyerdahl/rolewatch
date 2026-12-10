import { expect, test, type Page } from '@playwright/test';

const resumeText = {
  name: 'resume.txt',
  mimeType: 'text/plain',
  buffer: Buffer.from(
    'Work History\nStaff Engineer | Example Co\n• Built data pipelines in Python for the reporting team.',
  ),
};

const previewURL = '**/api/profile/resume/preview';

test('the web entry enforces request size limits before forwarding them', async ({
  baseURL,
  request,
}) => {
  const maxBytes = 5 * 1024 * 1024;
  const path = '/api/profile/resume/preview';
  const headers = { 'content-type': resumeText.mimeType };
  const upload = {
    method: 'POST',
    headers,
    body: new Blob([Buffer.alloc(maxBytes + 1, resumeText.buffer)]).stream(),
    duplex: 'half' as const,
  };
  const rejected = await fetch(new URL(path, baseURL), upload);
  expect(rejected.status).toBe(413);
  expect(rejected.headers.get('x-request-id')).toBeNull();
  expect(await rejected.json()).toEqual({
    detail: 'Choose a résumé file that is 5 MB or smaller.',
  });

  const accepted = await request.post(path, { headers, data: Buffer.alloc(maxBytes, 'A') });
  expect(accepted.status()).toBe(422);
  expect(await accepted.json()).toEqual({ detail: 'Use up to 40,000 characters of résumé text.' });

  // No other request needs more than 1 MB, so the entry refuses it before Next or the API buffers it.
  const large = await request.put('/api/profile', {
    headers: { 'content-type': 'application/json' },
    data: Buffer.alloc(2 * 1024 * 1024, ' '),
  });
  expect(large.status()).toBe(413);
});

for (const conflict of [false, true]) {
  test(
    conflict ? 'keeps a profile draft after a save conflict' : 'edits and removes screening notes',
    async ({ page }) => {
      const revision = 'a'.repeat(64);
      const message = 'Your profile changed. Reload Profile before saving these edits.';
      const editedText = 'Built a website for a food bank.';
      let facts = [{ id: 'manual-example', text: 'Volunteered at a food bank.' }];
      await page.route('**/api/profile', (route) => {
        if (route.request().method() === 'PUT') {
          const draft = route.request().postDataJSON();
          expect(draft.revision).toBe(revision);
          if (conflict) return route.fulfill({ status: 409, json: { detail: message } });
          facts = draft.facts;
        }
        return route.fulfill({ json: { revision, facts, languages: [] } });
      });
      await page.goto('/settings');
      const section = page.getByText('Screening notes', { exact: true });
      const note = page.getByRole('textbox', { name: 'Screening note 1', exact: true });
      await expect(note).toBeHidden();
      await section.click();
      await note.fill(editedText);
      const save = page.getByRole('button', { name: 'Save profile' });
      await save.click();
      if (conflict) {
        await expect(page.getByRole('alert').filter({ hasText: message })).toBeVisible();
        await expect(note).toHaveValue(editedText);
        return;
      }
      await expect(page.getByText('Profile saved.')).toBeVisible();
      expect(facts).toEqual([{ id: 'manual-example', text: editedText }]);
      await page.getByRole('button', { name: 'Remove screening note 1' }).click();
      await save.click();
      await expect(section).toHaveCount(0);
      expect(facts).toEqual([]);
    },
  );
}

test('reveals a missing role title when saving a collapsed work history item', async ({ page }) => {
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [], work_history: [] } }),
  );
  await page.goto('/settings');
  await page.getByRole('button', { name: 'Add role' }).click();
  const title = page.getByLabel('Role title');
  await expect(title).toBeHidden();
  await page.getByRole('button', { name: 'Save profile' }).click();
  await expect(title).toBeFocused();
});

async function mockResumePreview(page: Page) {
  await page.route(previewURL, (route) =>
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
}

test('keeps the selected résumé available when autofill fails', async ({ page }) => {
  const message =
    'Could not prepare a résumé draft. Try again or add your experience manually in Profile.';
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [], resume: { filename: 'previous.pdf' } } }),
  );
  await page.route(previewURL, (route) =>
    route.fulfill({ status: 503, json: { detail: message } }),
  );
  await page.goto('/settings');
  const picker = page.getByLabel('Choose résumé');
  const disclosure =
    /autofill profile sends the résumé text, including any contact details, to Rolewatch’s AI service/i;
  await expect(picker).toHaveAccessibleDescription(disclosure);
  const privacy = page.getByRole('link', { name: 'Privacy notice (opens in a new tab)' });
  await expect(privacy).toHaveAttribute('href', '/privacy');
  await expect(privacy).toHaveAttribute('target', '_blank');
  await expect(page.getByText('Last imported · previous.pdf')).toBeVisible();
  const steps = page.getByRole('list', { name: 'Résumé autofill steps' });
  await expect(steps).toBeHidden();
  await picker.setInputFiles(resumeText);
  await expect(steps).toBeVisible();
  const autofill = page.getByRole('button', { name: 'Autofill profile' });
  await expect(autofill).toHaveAccessibleDescription(disclosure);
  await autofill.click();
  const error = page.getByRole('region', { name: 'Résumé', exact: true }).getByRole('alert');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(autofill).toHaveAccessibleDescription(
    /Could not prepare a résumé draft.*in Profile\.$/,
  );
  await page.unroute(previewURL);
  await mockResumePreview(page);
  await autofill.click();
  await expect(page.getByRole('heading', { name: 'Review profile draft' })).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
});

test('shows résumé save progress and keeps the selected file when review is canceled', async ({
  page,
}) => {
  const message = 'Keep at most 40 entries in each résumé section.';
  const { promise: saving, resolve: releaseSave } = Promise.withResolvers<void>();
  const role = {
    id: 'saved-role',
    title: 'Staff Engineer',
    company: 'Example Co',
    period: '',
    responsibilities: [],
  };
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [], work_history: [role] } }),
  );
  await page.route('**/api/profile/resume', async (route) => {
    await saving;
    return route.fulfill({ status: 422, json: { detail: message } });
  });
  await mockResumePreview(page);
  await page.goto('/settings');
  const summary = page.getByText('Staff Engineer · Example Co', { exact: true });
  await summary.click();
  await expect(page.getByLabel('Role title')).toBeVisible();
  const language = page.getByRole('textbox', { name: 'Add a language' });
  await language.fill('Japanese');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  await page.getByRole('button', { name: 'Autofill profile' }).click();
  await expect(language).toBeHidden();
  const submit = page.getByRole('button', { name: 'Save to profile' });
  await submit.click();
  try {
    await expect(
      page.getByRole('status').filter({ hasText: 'Saving résumé details' }),
    ).toBeVisible();
    await expect(submit).toBeDisabled();
    await expect(submit).toHaveCSS('opacity', '0.55');
    const cancel = page.getByRole('button', { name: 'Cancel', exact: true });
    await expect(cancel).toBeDisabled();
    await expect(cancel).toHaveCSS('opacity', '1');
  } finally {
    releaseSave();
  }
  const error = page.getByRole('region', { name: 'Résumé', exact: true }).getByRole('alert');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(submit).toHaveAccessibleDescription(message);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(summary).toBeVisible();
  await expect(page.getByLabel('Role title')).toBeHidden();
  await expect(page.getByLabel('Choose another résumé')).toBeVisible();
  await expect(page.getByText('resume.txt', { exact: true })).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
  await expect(language).toHaveValue('Japanese');
});

test('saves the dismissed skill by name when the last suggestion is removed', async ({ page }) => {
  await mockResumePreview(page);
  await page.route('**/api/profile/resume', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.goto('/settings');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  await page.getByRole('button', { name: 'Autofill profile' }).click();
  await page.getByRole('button', { name: 'Remove suggested skill Python' }).click();
  const save = page.waitForRequest('**/api/profile/resume');
  await page.getByRole('button', { name: 'Save to profile' }).click();
  const payload = (await save).postDataJSON();
  expect(payload.dismissed_skills).toEqual(['Python']);
  expect(payload).not.toHaveProperty('skills');
});

test('shows every server validation message', async ({ page }) => {
  const messages = ['Field required', 'String should have at most 100 characters'];
  await page.route('**/api/profile', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.route('**/api/profile/resume', (route) =>
    route.fulfill({
      status: 422,
      json: {
        detail: messages.map((msg) => ({ msg })),
      },
    }),
  );
  await mockResumePreview(page);
  await page.goto('/settings');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  await page.getByRole('button', { name: 'Autofill profile' }).click();
  await page.getByRole('button', { name: 'Save to profile' }).click();
  await expect(
    page.getByRole('region', { name: 'Résumé', exact: true }).getByRole('alert'),
  ).toHaveText(messages.join('. '));
});

test('imports a PDF résumé into editable profile fields', async ({ page, request }) => {
  const initial = await (await request.get('/api/profile')).json();
  const emptyProfile = {
    facts: [],
    languages: [],
    work_history: [],
    education: [],
    certifications: [],
    missing_skills: [],
  };
  try {
    const reset = await request.put('/api/profile', { data: emptyProfile });
    expect(reset.ok()).toBe(true);
    await page.goto('/settings?onboarding=1');
    const experience = 'Built production retrieval services and shipped a hybrid search API.';
    const { promise: previewReady, resolve: releasePreview } = Promise.withResolvers<void>();
    let previewRequests = 0;
    await page.route(previewURL, async (route) => {
      previewRequests++;
      expect(route.request().postDataBuffer()?.subarray(0, 4).toString()).toBe('%PDF');
      await previewReady;
      return route.fulfill({
        json: {
          filename: 'resume.pdf',
          skills: ['Python', 'Qdrant'],
          languages: ['English'],
          work_history: [
            {
              id: 'work_history-fixture',
              title: 'Staff Engineer',
              company: 'Example Co',
              location: 'Remote',
              period: '2020 – Present',
              responsibilities: [experience],
            },
          ],
          education: [
            {
              id: 'education-fixture',
              name: 'BSc Computer Science',
              organization: 'Example University',
              period: '',
            },
          ],
          certifications: [
            {
              id: 'certification-fixture',
              name: 'AWS Solutions Architect',
              organization: '',
              period: '',
            },
          ],
        },
      });
    });
    const document = await page.context().newPage();
    await document.setContent(`<p>${experience}</p>`);
    const resume = await document.pdf({ format: 'A4' });
    await document.close();
    const files = await page.evaluateHandle(
      (bytes) => {
        const data = new DataTransfer();
        data.items.add(
          new File([new Uint8Array(bytes)], 'resume.pdf', { type: 'application/pdf' }),
        );
        return data;
      },
      [...resume],
    );
    await page.locator('.resume-dropzone').dispatchEvent('drop', { dataTransfer: files });
    await files.dispose();
    await expect(page.getByText('resume.pdf', { exact: true })).toBeVisible();
    const currentStep = page
      .getByRole('list', { name: 'Résumé autofill steps' })
      .locator('[aria-current=step]');
    await expect(currentStep).toHaveText('Autofill profile');
    expect(previewRequests).toBe(0);
    const autofill = page.getByRole('button', { name: 'Autofill profile' });
    await autofill.click();
    try {
      await expect(page.getByRole('status').filter({ hasText: 'Reading résumé' })).toBeVisible();
      await expect(autofill).toBeDisabled();
    } finally {
      releasePreview();
    }
    await expect(page.getByRole('heading', { name: 'Review profile draft' })).toBeVisible();
    await expect(currentStep).toHaveText('Review and save');
    const pythonChip = page.getByRole('listitem').filter({ hasText: 'Python' });
    const removePython = pythonChip.getByRole('button', { name: 'Remove suggested skill Python' });
    await expect(pythonChip).toHaveCSS('list-style-type', 'none');
    await expect(removePython).toHaveCSS('width', '24px');
    await expect(removePython).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await removePython.click();
    await expect(pythonChip).toHaveCount(0);
    const history = page.getByRole('region', { name: 'Work history' });
    const roleSummary = history.getByText('Staff Engineer · Example Co', { exact: true });
    const responsibilities = history.getByLabel('Responsibilities');
    const company = history.getByLabel('Company');
    await page.getByRole('button', { name: 'Save to profile' }).click();
    await expect(page.getByRole('status').filter({ hasText: 'Résumé imported.' })).toBeVisible();
    await expect(roleSummary).toBeVisible();
    await expect(responsibilities).toBeHidden();
    await roleSummary.press('Enter');
    await expect(responsibilities).toBeVisible();
    await expect(responsibilities).toHaveValue(experience);
    await expect(page.getByRole('button', { name: 'Remove Qdrant', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Remove Python', exact: true })).toHaveCount(0);
    await expect(page.getByRole('region', { name: 'Education' }).getByLabel('School')).toHaveValue(
      'Example University',
    );
    await expect(
      page.getByRole('region', { name: 'Certifications' }).getByLabel('Certification'),
    ).toHaveValue('AWS Solutions Architect');
    const saveProfile = page.getByRole('button', { name: 'Save profile' });
    await expect(saveProfile).toBeEnabled();
    await company.fill('Example Co Ltd');
    await saveProfile.click();
    await expect(page.getByText('Profile saved.')).toBeVisible();
    await page.goto('/settings?onboarding=1');
    await history.getByText('Staff Engineer · Example Co Ltd', { exact: true }).click();
    await expect(company).toBeVisible();
    await expect(company).toHaveValue('Example Co Ltd');
  } finally {
    const { revision } = await (await request.get('/api/profile')).json();
    const restored = await request.put('/api/profile', {
      data: { ...emptyProfile, ...initial, revision },
    });
    expect(restored.ok()).toBe(true);
  }
});

test('reviews résumé source text and saves the edited rewrite for search', async ({ page }) => {
  const original = 'Liderei a migração da plataforma para ClickHouse.';
  const rewrite = 'Led the platform migration to ClickHouse.';
  const edited = 'Led a data platform migration to ClickHouse.';
  const role = {
    id: 'work_history-rewrite-test',
    title: 'Data Engineer',
    company: 'Example Co',
    location: '',
    period: '2020–2022',
    responsibilities: [rewrite],
  };
  await page.route('**/api/profile/resume/preview', (route) =>
    route.fulfill({
      json: {
        filename: 'resume.txt',
        skills: [],
        languages: [],
        education: [],
        certifications: [],
        work_history: [role],
        work_source_quotes: { [role.id]: [original] },
      },
    }),
  );
  await page.route('**/api/profile/resume', (route) =>
    route.fulfill({ json: { facts: [], languages: [] } }),
  );
  await page.goto('/settings');
  await page.getByLabel('Choose résumé').setInputFiles({
    name: 'resume.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(original),
  });
  await page.getByRole('button', { name: 'Autofill profile' }).click();
  const review = page.getByRole('region', { name: 'Work history' });
  await review.getByText(`${role.title} · ${role.company}`, { exact: true }).click();
  await expect(review.getByLabel('Responsibilities')).toHaveValue(rewrite);
  await review.getByText('Original résumé wording').click();
  await expect(review.getByText(original)).toBeVisible();
  await review.getByLabel('Responsibilities').fill(edited);
  await page.getByRole('link', { name: 'Search preferences', exact: true }).click();
  await page.getByRole('link', { name: 'Profile', exact: true }).click();
  const summary = review.getByText(`${role.title} · ${role.company}`, { exact: true });
  await expect(summary).toBeVisible();
  await expect(review.getByLabel('Responsibilities')).toBeHidden();
  await summary.click();
  await expect(review.getByLabel('Responsibilities')).toBeVisible();
  await expect(review.getByLabel('Responsibilities')).toHaveValue(edited);
  const save = page.waitForRequest(
    (request) => new URL(request.url()).pathname === '/api/profile/resume',
  );
  await page.getByRole('button', { name: 'Save to profile' }).click();
  const payload = (await save).postDataJSON();
  expect(payload).not.toHaveProperty('skills');
  expect(payload).not.toHaveProperty('dismissed_skills');
  expect(payload).not.toHaveProperty('candidates');
  expect(payload.work_history[0].responsibilities).toEqual([edited]);
  expect(payload.work_source_quotes).toEqual({ [role.id]: [original] });
  await expect(page.getByText('Résumé imported.')).toBeVisible();
});

test('a résumé with no profile details says so in the chosen language', async ({
  page,
  context,
  baseURL,
}) => {
  await context.addCookies([{ name: 'rolewatch-locale', value: 'es', url: baseURL }]);
  await page.route(previewURL, (route) =>
    route.fulfill({
      json: { filename: 'resume.txt', skills: [], languages: [], work_history: [], education: [] },
    }),
  );
  await page.goto('/settings');
  await page.locator('input[type=file]').setInputFiles(resumeText);
  await page.getByRole('button', { name: 'Completar perfil automáticamente' }).click();
  await expect(page.locator('#resume-preview-error')).toHaveText(
    'No se encontraron datos del perfil. Prueba otro archivo o añade tu experiencia manualmente.',
  );
});

test('translates an existing résumé validation error on language change', async ({ page }) => {
  await page.goto('/settings');
  await page.locator('input[type=file]').setInputFiles({
    name: 'invalid.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('invalid'),
  });
  const error = page.locator('#resume-preview-error');
  await expect(error).toHaveText('Choose one PDF, DOCX, or TXT file.');
  await page.locator('.account-menu > summary').click();
  await page.locator('.account-language > summary').click();
  await page.getByRole('button', { name: 'Português', exact: true }).click();
  await expect(error).toHaveText('Escolha um arquivo PDF, DOCX ou TXT.');
});
