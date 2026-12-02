import { expect, test } from '@playwright/test';

test('previews a PDF résumé and saves editable profile fields', async ({ page, request }) => {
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
    expect((await (await page.request.get('/api/profile')).json()).work_history ?? []).toHaveLength(0);
    await expect(page.getByRole('region', { name: 'Work history' }).getByRole('group', { name: 'Staff Engineer', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Import résumé' }).click();
    await expect(page.getByText(/Résumé imported/)).toBeVisible();
    const workHistory = page.getByRole('region', { name: 'Work history' });
    const staffRole = workHistory.getByRole('group', { name: 'Staff Engineer', exact: true });
    await expect(staffRole.getByLabel('Role title')).toHaveValue('Staff Engineer');
    await expect(staffRole.getByLabel('Company')).toHaveValue('Example Co');
    await expect(staffRole.getByLabel('Location')).toHaveValue('Remote');
    await expect(staffRole.getByLabel('Dates')).toHaveValue('2020 – Present');
    await expect(staffRole.getByLabel('Responsibilities')).toHaveValue(experience);
    await expect(workHistory.getByRole('group', { name: 'Developer', exact: true }).getByLabel('Company')).toHaveValue('Example Studio');
    const importedSkill = page.getByRole('button', { name: 'Remove Qdrant', exact: true });
    await expect(importedSkill).toBeVisible();
    await expect(importedSkill.locator('..')).toHaveText(/^Qdrant\s*×$/);
    await expect(page.getByRole('region', { name: 'Education' }).getByLabel('School')).toHaveValue('Example University');
    await expect(page.getByRole('region', { name: 'Certifications' }).getByLabel('Certification')).toHaveValue('AWS Solutions Architect');
    await expect(page.getByRole('button', { name: 'Remove language english' })).toBeVisible();
    await expect(workHistory.getByRole('checkbox')).toHaveCount(0);
    await staffRole.getByLabel('Company').fill('Example Co Ltd');
    await page.getByLabel('Add a language').fill('French');
    await page.getByRole('button', { name: 'Add language', exact: true }).click();
    await page.getByRole('button', { name: 'Remove language english' }).click();
    await page.getByRole('button', { name: 'Save profile' }).click();
    await expect(page.getByText('Profile saved.')).toBeVisible();
    const profile = await (await page.request.get('/api/profile')).json();
    expect(profile.work_history[0].company).toBe('Example Co Ltd');
    expect(profile.languages).toContain('french');
    expect(profile.languages).not.toContain('english');
  } finally {
    const restored = await request.put('/api/profile', { data: { ...emptyProfile, ...initial } });
    expect(restored.ok()).toBe(true);
  }
});
