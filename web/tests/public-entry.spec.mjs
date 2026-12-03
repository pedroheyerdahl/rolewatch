import { expect, test } from '@playwright/test';

test('the root shows the landing page and opens the workspace at /app', async ({ page, baseURL }) => {
  await page.goto('/?utm_source=test');
  await expect(page).toHaveURL(new URL('/?utm_source=test', baseURL).href);
  await expect(page.getByRole('heading', { name: /Job hunt far beyond the usual boards/ })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'From résumé to first matches' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Manage matches and applications' })).toBeVisible();
  const videos = page.locator('video[loop][playsinline]');
  await expect(videos).toHaveCount(2);
  await videos.first().scrollIntoViewIfNeeded();
  await expect(videos.first()).toHaveJSProperty('muted', true);
  await expect.poll(() => videos.first().evaluate(video => video.currentTime)).toBeGreaterThan(0);
  const diagram = page.getByRole('figure', { name: /^Your résumé and search brief guide adaptive search/ });
  await diagram.scrollIntoViewIfNeeded();
  await expect.poll(() => diagram.locator('.flow-pulse').first().evaluate(path => getComputedStyle(path).animationName)).not.toBe('none');
  await page.getByRole('navigation', { name: 'Account' }).getByRole('link', { name: 'Open workspace' }).click();
  await expect(page).toHaveURL(/\/app$/);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('old landing and workspace links redirect without losing their query parameters', async ({ request }) => {
  for (const [from, to] of [['/welcome?utm_source=test', '/?utm_source=test'], ['/?view=criteria&onboarding=1', '/app?view=criteria&onboarding=1']]) {
    const response = await request.get(from, { maxRedirects: 0 });
    expect(response.status()).toBe(307);
    expect(response.headers()['cache-control']).toContain('no-store');
    expect(new URL(response.headers().location, response.url()).href).toBe(new URL(to, response.url()).href);
  }
});
