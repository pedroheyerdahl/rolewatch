import { expect, test } from '@playwright/test';

test('Paper’s Dot Orbit moves behind the landing hero without pointer input', async ({ page }) => {
  await page.goto('/');
  const orbit = page.locator('.landing-dot-orbit [data-paper-shader] canvas');
  await expect(orbit).toBeVisible({ timeout: 4_000 });
  const initial = await orbit.screenshot();
  await expect.poll(async () => (await orbit.screenshot()).equals(initial)).toBe(false);
});

test('Dot Orbit follows the pointer and recenters when it leaves the hero', async ({ page }) => {
  await page.goto('/');
  const orbit = page.locator('.landing-dot-orbit [data-paper-shader]');
  await expect(orbit).toBeVisible();
  const { x, y, width, height } = await page.locator('.hero').boundingBox();
  const offset = () => orbit.evaluate(layer => new DOMMatrix(getComputedStyle(layer).transform).m41);

  await page.mouse.move(x + width * 0.82, y + height / 2);
  await expect.poll(offset).toBeGreaterThan(5);
  await page.mouse.move(x + width * 0.18, y + height / 2);
  await expect.poll(offset).toBeLessThan(-5);
  await page.mouse.move(x + width / 2, y - 10);
  await expect.poll(offset).toBe(0);
});

test('reduced motion keeps Dot Orbit still while the pointer moves', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/');
  const orbit = page.locator('.landing-dot-orbit [data-paper-shader]');
  await expect(orbit).toBeVisible();
  const { x, y, width, height } = await page.locator('.hero').boundingBox();
  await page.mouse.move(x + width * 0.82, y + height / 2);
  await expect(orbit).toHaveCSS('transform', 'none');
});

test('the root shows the landing page and opens the workspace at /app', async ({ page, baseURL }) => {
  await page.goto('/?utm_source=test');
  await expect(page).toHaveURL(new URL('/?utm_source=test', baseURL).href);
  await expect(page.getByRole('heading', { name: /Job hunt far beyond the usual boards/ })).toBeVisible();
  const diagram = page.getByRole('figure', { name: /^Your résumé and search brief guide adaptive search/ });
  await diagram.scrollIntoViewIfNeeded();
  const decisions = diagram.locator('.decisions-node');
  const matchIcon = await diagram.locator('.inbox-node .flow-icon').boundingBox();
  const decisionIcon = await decisions.locator('.flow-icon').boundingBox();
  const decisionTitle = await decisions.getByText('Apply or skip', { exact: true }).boundingBox();
  expect(decisionIcon, 'the decision and match icons are the same size').toMatchObject({
    width: matchIcon.width,
    height: matchIcon.height,
  });
  expect(decisionIcon.y + decisionIcon.height, 'the decision icon is above its title').toBeLessThanOrEqual(decisionTitle.y);
  await expect.poll(() => diagram.locator('.flow-pulse').first().evaluate(path => getComputedStyle(path).animationName)).not.toBe('none');
  await page.getByRole('navigation', { name: 'Account' }).getByRole('link', { name: 'Open workspace' }).click();
  await expect(page).toHaveURL(/\/app$/);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('walkthroughs autoplay and offer manual playback if blocked', async ({ page }) => {
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play;
    let clicked = false;
    document.addEventListener('click', () => { clicked = true; }, true);
    HTMLMediaElement.prototype.play = function () {
      return !clicked && this.src.includes('/management-')
        ? Promise.reject(new DOMException('Autoplay blocked', 'NotAllowedError')) : play.call(this);
    };
  });
  await page.goto('/');
  const setup = page.getByRole('figure', { name: /setup and first search recording/ }).locator('video[loop][playsinline]');
  const management = page.getByRole('figure', { name: /match and application management recording/ });
  const video = management.locator('video[loop][playsinline]');
  await setup.scrollIntoViewIfNeeded();
  await expect(setup).toHaveJSProperty('muted', true);
  await expect.poll(() => setup.evaluate(element => element.currentTime)).toBeGreaterThan(0);
  await video.scrollIntoViewIfNeeded();
  await management.getByRole('button', { name: 'Play walkthrough', exact: true }).click();
  await expect.poll(() => video.evaluate(element => element.currentTime)).toBeGreaterThan(0);
  await management.getByRole('button', { name: 'Pause walkthrough', exact: true }).click();
  await expect(video).toHaveJSProperty('paused', true);
  await expect(management.getByRole('button', { name: 'Resume walkthrough', exact: true })).toBeVisible();
});

test('old landing and workspace links redirect without losing their query parameters', async ({ request }) => {
  for (const [from, to] of [['/welcome?utm_source=test', '/?utm_source=test'], ['/?view=criteria&onboarding=1', '/app?view=criteria&onboarding=1']]) {
    const response = await request.get(from, { maxRedirects: 0 });
    expect(response.status()).toBe(307);
    expect(response.headers()['cache-control']).toContain('no-store');
    expect(new URL(response.headers().location, response.url()).href).toBe(new URL(to, response.url()).href);
  }
});
