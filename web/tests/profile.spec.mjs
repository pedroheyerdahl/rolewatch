import { expect, test } from '@playwright/test';

const resumeText = {
  name: 'resume.txt', mimeType: 'text/plain',
  buffer: Buffer.from('Work History\nStaff Engineer | Example Co\n• Built data pipelines in Python for the reporting team.'),
};

const previewURL = '**/api/profile/resume/preview';
async function mockResumePreview(page) {
  await page.route(previewURL, route => route.fulfill({ json: {
    filename: 'resume.txt', skills: ['Python'], languages: [], work_history: [],
    work_source_quotes: {}, education: [], certifications: [], unassigned_candidates: [],
  } }));
}

test('shows a résumé preview error below the file picker and clears it on retry', async ({ page }) => {
  const message = 'Could not prepare a résumé draft. Try again or add your experience manually in Profile.';
  await page.route(previewURL, route => route.fulfill({ status: 503, json: { detail: message } }));
  await page.goto('/?view=profile');
  const picker = page.getByLabel('Choose résumé');
  await expect(picker).toHaveAccessibleDescription(/choosing a file sends its text.*to the AI service/i);
  await picker.setInputFiles(resumeText);
  const error = page.locator('.resume-file-button ~ [role=alert]');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(picker).toHaveAccessibleDescription(/Could not prepare a résumé draft.*in Profile\.$/);
  await page.unroute(previewURL);
  await mockResumePreview(page);
  await picker.setInputFiles(resumeText);
  await expect(page.getByRole('heading', { name: 'Review profile draft' })).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
});

test('shows a résumé save error below the import button and clears it on cancel', async ({ page }) => {
  const message = 'Keep at most 40 entries in each résumé section.';
  await page.route('**/api/profile/resume', route => route.fulfill({ status: 422, json: { detail: message } }));
  await mockResumePreview(page);
  await page.goto('/?view=profile');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  const submit = page.getByRole('button', { name: 'Save to profile' });
  await submit.click();
  const error = page.locator('.resume-preview button[type=submit] ~ [role=alert]');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(submit).toHaveAccessibleDescription(message);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(page.getByLabel('Choose résumé')).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
});

test('shows every server validation message', async ({ page }) => {
  const messages = ['Field required', 'String should have at most 100 characters'];
  await page.route('**/api/profile', route => route.fulfill({ json: { facts: [], languages: [] } }));
  await page.route('**/api/profile/resume', route => route.fulfill({ status: 422, json: {
    detail: messages.map((msg) => ({ msg })),
  } }));
  await mockResumePreview(page);
  await page.goto('/?view=profile');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  await page.getByRole('button', { name: 'Save to profile' }).click();
  await expect(page.locator('.resume-preview button[type=submit] ~ [role=alert]')).toHaveText(messages.join('. '));
});

test('imports a PDF résumé into editable profile fields', async ({ page, request }) => {
  const initial = await (await request.get('/api/profile')).json();
  const emptyProfile = { facts: [], languages: [], work_history: [], education: [], certifications: [], missing_skills: [] };
  try {
    const reset = await request.put('/api/profile', { data: emptyProfile });
    expect(reset.ok()).toBe(true);
    await page.goto('/?view=profile&onboarding=1');
    const experience = 'Built production retrieval services and shipped a hybrid search API.';
    await page.route('**/api/profile/resume/preview', async route => {
      expect(route.request().postDataBuffer()?.subarray(0, 4).toString()).toBe('%PDF');
      return route.fulfill({ json: {
        filename: 'resume.pdf', unassigned_candidates: [],
        skills: ['Python', 'Qdrant'], languages: ['English'],
        work_history: [{ id: 'work_history-fixture', title: 'Staff Engineer', company: 'Example Co',
          location: 'Remote', period: '2020 – Present', responsibilities: [experience] }],
        education: [{ id: 'education-fixture', name: 'BSc Computer Science', organization: 'Example University', period: '' }],
        certifications: [{ id: 'certification-fixture', name: 'AWS Solutions Architect', organization: '', period: '' }],
      } });
    });
    const document = await page.context().newPage();
    await document.setContent(`<main style="font: 14px sans-serif">${[
      'Work History', 'Staff Engineer', 'Example Co, Remote 2020 – Present', `• ${experience}`,
      'Developer', 'Example Studio', 'Jan 2018 - Dec 2019', '• Developed data services for the reporting team.',
      'Skills', 'Data platforms: Python, Qdrant', 'Education', 'Example University', 'BSc Computer Science',
      'Certifications', 'AWS Solutions Architect', 'Languages: English (fluent)',
    ].map(line => `<div>${line}</div>`).join('')}</main>`);
    const resume = await document.pdf({ format: 'A4' });
    await document.close();
    await page.locator('input[type=file]').setInputFiles({ name: 'resume.pdf', mimeType: 'application/pdf', buffer: resume });
    await expect(page.getByRole('heading', { name: 'Review profile draft' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Work history' }).getByRole('group', { name: 'Staff Engineer', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Save to profile' }).click();
    await expect(page.locator('.resume-file-button ~ [role=status]').filter({ hasText: 'Résumé imported.' })).toBeVisible();
    const role = page.getByRole('group', { name: 'Staff Engineer', exact: true });
    await expect(role.getByLabel('Responsibilities')).toHaveValue(experience);
    await expect(page.getByRole('button', { name: 'Remove Qdrant', exact: true })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Education' }).getByLabel('School')).toHaveValue('Example University');
    await expect(page.getByRole('region', { name: 'Certifications' }).getByLabel('Certification')).toHaveValue('AWS Solutions Architect');
    await role.getByLabel('Company').fill('Example Co Ltd');
    await page.getByRole('button', { name: 'Save profile' }).click();
    await expect(page.getByText('Profile saved.')).toBeVisible();
    await page.reload();
    await expect(role.getByLabel('Company')).toHaveValue('Example Co Ltd');
  } finally {
    const restored = await request.put('/api/profile', { data: { ...emptyProfile, ...initial } });
    expect(restored.ok()).toBe(true);
  }
});

test('reviews résumé source text and saves the edited rewrite for search', async ({ page }) => {
  const original = 'Liderei a migração da plataforma para ClickHouse.';
  const rewrite = 'Led the platform migration to ClickHouse.';
  const edited = 'Led a data platform migration to ClickHouse.';
  const role = {
    id: 'work_history-rewrite-test', title: 'Data Engineer', company: 'Example Co',
    location: '', period: '2020–2022', responsibilities: [rewrite],
  };
  const candidate = {
    source: 'Mantive os modelos de relatórios em dbt.',
    text: 'Maintained the dbt reporting models.',
    suggested_text: 'Maintained the dbt reporting models.',
  };
  await page.route('**/api/profile/resume/preview', route => route.fulfill({ json: {
    filename: 'resume.txt', skills: [], languages: [], education: [], certifications: [],
    work_history: [role], work_source_quotes: { [role.id]: [original] }, unassigned_candidates: [candidate],
  } }));
  await page.route('**/api/profile/resume', route => route.fulfill({ json: { facts: [], languages: [] } }));
  await page.goto('/?view=profile');
  await page.getByLabel('Choose résumé').setInputFiles({
    name: 'resume.txt', mimeType: 'text/plain', buffer: Buffer.from(original),
  });
  const review = page.getByRole('group', { name: role.title, exact: true });
  await expect(review.getByLabel('Responsibilities')).toHaveValue(rewrite);
  await review.getByText('Original résumé wording').click();
  await expect(review.getByText(original)).toBeVisible();
  await review.getByLabel('Responsibilities').fill(edited);
  await page.getByRole('textbox', { name: 'Experience', exact: true }).fill('Maintained our reporting models in dbt.');
  const save = page.waitForRequest(request => new URL(request.url()).pathname === '/api/profile/resume');
  await page.getByRole('button', { name: 'Save to profile' }).click();
  const payload = (await save).postDataJSON();
  expect(payload.work_history[0].responsibilities).toEqual([edited]);
  expect(payload.work_source_quotes).toEqual({ [role.id]: [original] });
  expect(payload.candidates).toEqual([{ ...candidate, text: 'Maintained our reporting models in dbt.' }]);
  await expect(page.getByText('Résumé imported.')).toBeVisible();
});
