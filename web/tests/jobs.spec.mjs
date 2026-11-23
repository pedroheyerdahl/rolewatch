import { expect, test } from '@playwright/test';

test('search, open a match, submit it, and find it in Applications', async ({ page }) => {
  const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';
  // Exercise the real UI, API and worker with key-free demo fixtures in the test database.
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/api/runs' && request.method() === 'POST') {
      await route.continue({ postData: JSON.stringify({ kind: 'demo' }) });
    } else if (url.pathname === '/api/runs' || url.pathname.startsWith('/api/jobs/')) {
      url.searchParams.set('workspace', 'demo');
      await route.continue({ url: url.href });
    } else {
      await route.continue();
    }
  });

  await page.goto(origin);
  const presets = page.getByRole('navigation', { name: 'Job views' });
  await expect(presets.getByRole('link', { name: 'To review' })).toHaveAttribute('aria-current', 'page');
  await page.getByRole('button', { name: 'Run search' }).click();
  const atlas = page.getByRole('button', { name: /Atlas Data.*Staff Data Platform Engineer/ });
  await expect(atlas).toBeVisible();
  await atlas.click();
  const detail = page.getByRole('complementary', { name: 'Job details' });
  await expect(detail.getByRole('link', { name: /Open posting|Open application/ })).toBeVisible();
  await detail.getByRole('button', { name: 'Mark submitted' }).click();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
  await expect(detail.getByRole('button', { name: 'Skip' })).toHaveCount(0);
  await expect(atlas).toHaveCount(0);
  await presets.getByRole('link', { name: 'Applications' }).click();
  await expect(atlas).toContainText('Submitted');
  await expect(atlas).toContainText('Status updated');
  await expect(page.getByRole('button', { name: /Northstar AI.*Senior Agent Systems Engineer/ })).toHaveCount(0);

  await presets.getByRole('link', { name: 'To review' }).click();
  const indexWorks = page.getByRole('button', { name: /Index Works.*Senior Knowledge Systems Engineer/ });
  await indexWorks.click();
  await expect(detail.getByRole('button', { name: 'Skip' })).toBeVisible();
  const response = await page.request.get(origin + '/api/jobs/browse?workspace=demo&queue=review');
  const job = (await response.json()).jobs.find(({ company }) => company === 'Index Works');
  const update = await page.request.put(origin + `/api/jobs/${job.id}/application?workspace=demo`, {
    data: { status: 'Submitted' },
  });
  expect(update.ok()).toBeTruthy();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(indexWorks).toHaveCount(0);
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
  await expect(detail.getByRole('button', { name: 'Skip' })).toHaveCount(0);

  await presets.getByRole('link', { name: 'Screened out' }).click();
  const excluded = page.getByRole('button', { name: /Bright SaaS.*Senior Product Engineer/ });
  await excluded.click();
  await expect(detail.getByText('Build billing and account settings', { exact: true })).toBeVisible();
  await detail.getByRole('button', { name: 'Restore to review' }).click();
  await expect(excluded).toHaveCount(0);
  await presets.getByRole('link', { name: 'To review' }).click();
  await excluded.click();
  await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Not applied yet');
  await detail.getByText('Original screening before restore').click();
  await expect(detail.getByText('Build billing and account settings', { exact: true })).toBeVisible();
});
