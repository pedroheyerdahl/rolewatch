import { expect, test } from '@playwright/test';

const resumeText = {
  name: 'resume.txt', mimeType: 'text/plain',
  buffer: Buffer.from('Work History\nStaff Engineer | Example Co\n• Built data pipelines in Python for the reporting team.'),
};

test('shows a résumé preview error below the file picker and clears it on retry', async ({ page }) => {
  const message = 'Résumé analysis is unavailable. Try again.';
  const previewURL = '**/api/profile/resume/preview';
  await page.route(previewURL, route => route.fulfill({ status: 503, json: { detail: message } }));
  await page.goto('/?view=profile');
  const picker = page.getByLabel('Choose résumé');
  await picker.setInputFiles(resumeText);
  const error = page.locator('.resume-file-button ~ [role=alert]');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(picker).toHaveAccessibleDescription(message);
  await page.unroute(previewURL);
  await picker.setInputFiles(resumeText);
  await expect(page.getByRole('heading', { name: 'Review résumé' })).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
});

test('shows a résumé save error below the import button and clears it on cancel', async ({ page }) => {
  const message = 'Keep at most 40 entries in each résumé section.';
  await page.route('**/api/profile/resume', route => route.fulfill({ status: 422, json: { detail: message } }));
  await page.goto('/?view=profile');
  await page.getByLabel('Choose résumé').setInputFiles(resumeText);
  const submit = page.getByRole('button', { name: 'Import résumé' });
  await submit.click();
  const error = page.locator('.resume-preview button[type=submit] ~ [role=alert]');
  await expect(error).toHaveText(message);
  await expect(error).toHaveClass(/\berror\b/);
  await expect(submit).toHaveAccessibleDescription(message);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(page.getByLabel('Choose résumé')).toBeVisible();
  await expect(page.getByRole('alert').filter({ hasText: message })).toHaveCount(0);
});

test('imports a PDF résumé into editable profile fields', async ({ page, request }) => {
  const initial = await (await request.get('/api/profile')).json();
  const emptyProfile = { facts: [], languages: [], work_history: [], education: [], certifications: [], missing_skills: [] };
  try {
    const reset = await request.put('/api/profile', { data: emptyProfile });
    expect(reset.ok()).toBe(true);
    await page.goto('/?view=profile&onboarding=1');
    const experience = 'Built production retrieval services and shipped a hybrid search API.';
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
    await expect(page.getByRole('heading', { name: 'Review résumé' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Work history' }).getByRole('group', { name: 'Staff Engineer', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Import résumé' }).click();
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
