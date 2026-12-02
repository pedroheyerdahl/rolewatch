import { expect, test } from '@playwright/test';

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
        filename: 'resume.pdf', candidates: [], unassigned_candidates: [], retired: [],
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
    await expect(page.getByRole('heading', { name: 'Review résumé' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Work history' }).getByRole('group', { name: 'Staff Engineer', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Import résumé' }).click();
    await expect(page.getByText(/Résumé imported/)).toBeVisible();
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
