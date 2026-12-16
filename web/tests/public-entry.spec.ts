import { expect, test } from '@playwright/test';
import type { PaperShaderElement } from '@paper-design/shaders';
import { campaignPath, siteOrigin } from '../lib/public-site';

test('campaign links preserve the origin, query, and fragment of safe destinations', () => {
  const campaign = new URLSearchParams('utm_source=community&utm_campaign=launch');
  const local = `${siteOrigin}//example.test/guide?extra=1`;
  const external = '//example.test/guide';
  expect(campaignPath(`${local}#intro`, campaign)).toBe(`${local}&${campaign}#intro`);
  expect(campaignPath(external, campaign)).toBe(external);
});

test('Dot Orbit keeps moving and can be paused', async ({ page }) => {
  await page.goto('/');
  const orbit = page.locator('.hero [data-paper-shader]');
  await expect(orbit).toBeVisible({ timeout: 4_000 });
  const pause = page.getByRole('button', { name: 'Pause background animation' });
  await expect(pause).toHaveCSS('opacity', '0');
  const frame = () =>
    orbit.evaluate((layer) => (layer as PaperShaderElement).paperShaderMount!.getCurrentFrame());
  await page.waitForTimeout(4700);
  const afterIntro = await frame();
  await expect.poll(frame).toBeGreaterThan(afterIntro + 15);

  await page.getByLabel('Language', { exact: true }).press('Tab');
  await expect(pause).toBeFocused();
  await expect(pause).toHaveCSS('opacity', '1');
  await page.keyboard.press('Space');
  const paused = await frame();
  await page.mouse.move(200, 200);
  await expect(page.getByRole('button', { name: 'Resume background animation' })).toBeVisible();
  expect(await frame()).toBe(paused);
  await page.keyboard.press('Space');
  await expect.poll(frame).toBeGreaterThan(paused + 15);
  await page.keyboard.press('Tab');
  await expect(pause).toHaveCSS('opacity', '0');
});

test('Dot Orbit grows and recolors nearby dots while distant dots stay unchanged', async ({
  page,
}) => {
  await page.goto('/');
  const orbit = page.locator('.hero [data-paper-shader]');
  await expect(orbit).toBeVisible();
  const { x, y, width, height } = (await page.locator('.hero').boundingBox())!;
  await orbit.evaluate((layer) => (layer as PaperShaderElement).paperShaderMount!.setSpeed(0));
  const sample = () =>
    orbit.evaluate((layer) => {
      const mount = (layer as PaperShaderElement).paperShaderMount!;
      mount.setFrame(2800);
      const canvas = mount.canvasElement;
      const context = canvas.getContext('webgl2')!;
      const region = (x: number, y: number) => {
        const pixels = new Uint8Array(100 * 100 * 4);
        context.readPixels(
          Math.round(x * canvas.width) - 50,
          Math.round(y * canvas.height) - 50,
          100,
          100,
          context.RGBA,
          context.UNSIGNED_BYTE,
          pixels,
        );
        let coverage = 0;
        let bright = 0;
        let digest = 0;
        for (let i = 0; i < pixels.length; i += 4) {
          if (pixels[i + 3] > 40) coverage++;
          if (pixels[i + 3] > 200 && pixels[i + 1] > pixels[i]) bright++;
          digest =
            (Math.imul(digest, 31) +
              pixels[i] +
              3 * pixels[i + 1] +
              7 * pixels[i + 2] +
              11 * pixels[i + 3]) |
            0;
        }
        return { coverage, bright, digest };
      };
      return { near: region(0.8, 0.3), far: region(0.2, 0.3) };
    });

  const before = await sample();
  expect(before.far.coverage).toBeGreaterThan(0);
  await page.mouse.move(x + width * 0.8, y + height * 0.7);
  await expect
    .poll(async () => (await sample()).near.coverage)
    .toBeGreaterThan(before.near.coverage);
  const highlighted = await sample();
  expect(highlighted.near.bright).toBeGreaterThan(before.near.bright);
  expect(highlighted.far).toEqual(before.far);
  await expect(orbit).toHaveCSS('transform', 'none');
  await page.mouse.move(x + width / 2, y - 10);
  await expect.poll(sample).toEqual(before);
});

test('reduced motion keeps the landing animations still', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/');
  const canvas = page.locator('.landing-dot-orbit canvas');
  await expect(canvas).toBeVisible();
  const still = await canvas.screenshot();
  const { x, y, width, height } = (await page.locator('.hero').boundingBox())!;
  await page.mouse.move(x + width * 0.82, y + height / 2);
  expect((await canvas.screenshot()).equals(still)).toBe(true);
  await expect(page.getByRole('button', { name: 'Pause background animation' })).toBeHidden();
  const walkthrough = page.getByRole('figure', { name: /setup and first search recording/ });
  await walkthrough.scrollIntoViewIfNeeded();
  await expect(walkthrough.locator('video')).toHaveJSProperty('paused', true);
  await expect(walkthrough.locator('.demo-toggle')).toBeHidden();
});

test('the dot field fades into the landing page background at each edge', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await page.goto('/');
  await expect(page.locator('.landing-dot-orbit canvas')).toBeVisible();
  const screenshot = await page.locator('.hero').screenshot();
  const edgeDifference = await page.evaluate(async (png) => {
    const image = new Image();
    image.src = `data:image/png;base64,${png}`;
    await image.decode();
    const canvas = document.createElement('canvas');
    const { width, height } = image;
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext('2d')!;
    context.drawImage(image, 0, 0);
    const background = getComputedStyle(document.querySelector('.landing')!)
      .backgroundColor.match(/\d+/g)!
      .map(Number);
    // Fractional layout rounding can include the next section's border in the final row.
    const edges = [
      context.getImageData(0, 0, width, 1),
      context.getImageData(0, height - 2, width, 1),
      context.getImageData(0, 0, 1, height - 1),
      context.getImageData(width - 1, 0, 1, height - 1),
    ];
    return Math.max(
      ...edges.map(({ data }) =>
        data.reduce(
          (max, channel, index) =>
            index % 4 === 3 ? max : Math.max(max, Math.abs(channel - background[index % 4])),
          0,
        ),
      ),
    );
  }, screenshot.toString('base64'));
  expect(edgeDifference).toBeLessThanOrEqual(1);
});

test('the root shows the landing page and opens the workspace at /inbox', async ({
  page,
  baseURL,
}) => {
  await page.goto('/?utm_source=test');
  await expect(page).toHaveURL(new URL('/?utm_source=test', baseURL).href);
  await expect(
    page.getByRole('heading', { name: 'Spend less time looking for jobs.' }),
  ).toBeVisible();
  const diagram = page.getByRole('figure', {
    name: 'How openings reach your inbox',
  });
  await diagram.scrollIntoViewIfNeeded();
  await expect(
    diagram.getByText(
      'When matches refresh, your applications and skipped roles stay where you put them.',
    ),
  ).toBeVisible();
  await expect(diagram.getByRole('listitem').locator('strong')).toHaveText([
    'Shared job index',
    'Match to your profile',
    'Your inbox',
    'Apply or skip',
  ]);
  const matchLinks = page.getByRole('link', { name: 'Start my search', exact: true });
  await expect(matchLinks.last()).toHaveAttribute('href', '/inbox');
  await matchLinks.first().click();
  await expect(page).toHaveURL(/\/inbox$/);
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('walkthroughs autoplay and offer manual playback if blocked', async ({ page }) => {
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play;
    let clicked = false;
    document.addEventListener(
      'click',
      () => {
        clicked = true;
      },
      true,
    );
    HTMLMediaElement.prototype.play = function () {
      this.dataset.playAttempts = String(Number(this.dataset.playAttempts ?? 0) + 1);
      const management = this.src.includes('/management-');
      if (!clicked && management) {
        return Promise.reject(new DOMException('Autoplay blocked', 'NotAllowedError'));
      }
      const playback = play.call(this);
      if (management && this.src.endsWith('-phone.mp4')) {
        // Recheck playback while the new clip is still starting.
        document.dispatchEvent(new Event('visibilitychange'));
      }
      return playback;
    };
  });
  await page.goto('/');
  const setup = page.getByRole('figure', { name: /setup and first search recording/ });
  const management = page.getByRole('figure', {
    name: /match and application management recording/,
  });
  await expect(setup.getByText('Rolewatch · Example search')).toHaveCount(0);
  await expect(management.getByText('Rolewatch · Example workspace')).toHaveCount(0);
  const firstVideo = setup.locator('video[loop][playsinline]');
  const video = management.locator('video[loop][playsinline]');
  await firstVideo.scrollIntoViewIfNeeded();
  await expect(firstVideo).toHaveJSProperty('muted', true);
  await expect
    .poll(() => firstVideo.evaluate((element) => (element as HTMLVideoElement).currentTime))
    .toBeGreaterThan(0.25);
  await expect(firstVideo).toHaveAttribute('data-play-attempts', '1');
  await video.scrollIntoViewIfNeeded();
  await management.getByRole('button', { name: 'Play walkthrough', exact: true }).click();
  await expect
    .poll(() => video.evaluate((element) => (element as HTMLVideoElement).currentTime))
    .toBeGreaterThan(0);
  const pause = management.getByRole('button', { name: 'Pause walkthrough', exact: true });
  await pause.press('Space');
  await expect(video).toHaveJSProperty('paused', true);
  const resume = management.getByRole('button', { name: 'Resume walkthrough', exact: true });
  await expect(video).toHaveAttribute('src', /management-.*-desktop\.mp4$/);
  const attempts = Number(await video.getAttribute('data-play-attempts'));
  const { promise: phoneClip, resolve: releasePhoneClip } = Promise.withResolvers<void>();
  await page.route('**/landing/management-*-phone.mp4', async (route) => {
    await phoneClip;
    await route.continue();
  });
  await page.setViewportSize({ width: 540, height: 800 });
  await expect(video).toHaveAttribute('src', /management-.*-phone\.mp4$/);
  await expect(video).toHaveAttribute('data-play-attempts', String(attempts));
  await video.scrollIntoViewIfNeeded();
  try {
    await resume.click();
    await expect(video).toHaveAttribute('data-play-attempts', String(attempts + 1));
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(video).toHaveJSProperty('paused', true);
  } finally {
    releasePhoneClip();
  }
  await video.scrollIntoViewIfNeeded();
  await expect
    .poll(() => video.evaluate((element) => (element as HTMLVideoElement).currentTime))
    .toBeGreaterThan(0);
  await expect(pause).toBeVisible();
});

test('uses responsive walkthroughs without a static match card', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await page.goto('/');
  await expect(page.getByText('Example from the job inbox', { exact: true })).toHaveCount(0);
  const walkthrough = page.getByRole('figure', { name: 'Rolewatch Stats & Trends recording' });
  await expect(walkthrough).toBeVisible();
  const poster = walkthrough.getByRole('img');
  const posterSource = () => poster.evaluate((image: HTMLImageElement) => image.currentSrc);
  await expect.poll(posterSource).toMatch(/stats-dark-desktop\.webp$/);
  await expect(poster).toHaveJSProperty('naturalWidth', 1090);

  const steps = page.locator('.demo-steps > li');
  await expect(steps).toHaveCount(9);
  for (const width of [768, 390]) {
    await page.setViewportSize({ width, height: 844 });
    const stacked = await steps.evaluateAll((rows) =>
      rows.every((row) => {
        const { left, right, top, width } = row.getBoundingClientRect();
        const list = row.parentElement!.getBoundingClientRect();
        const previous = row.previousElementSibling?.getBoundingClientRect();
        const fullWidth = width > 0 && left === list.left && right === list.right;
        return fullWidth && (!previous || top >= previous.bottom);
      }),
    );
    expect(stacked, `each walkthrough uses full-width rows at ${width}px`).toBe(true);
  }
  await expect.poll(posterSource).toMatch(/stats-dark-phone\.webp$/);
  await expect(poster).toHaveJSProperty('naturalWidth', 390);
  const video = walkthrough.locator('video');
  await expect(video).toHaveJSProperty('paused', true);

  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'no-preference' });
  await video.scrollIntoViewIfNeeded();
  await expect(video).toHaveAttribute('src', '/landing/stats-dark-phone.mp4');
  await expect(video).toHaveJSProperty('paused', false);
});

test('admin pages are unavailable without hosted sign-in', async ({ request }) => {
  for (const path of ['/admin', '/admin/crawls', '/admin/matching', '/admin/feedback']) {
    expect((await request.get(path, { maxRedirects: 0 })).status()).toBe(404);
  }
});

for (const width of [320, 1280]) {
  test(`the language menu stays on the right at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.goto('/');
    const header = page.locator('.public-header');
    const toggle = header.locator('summary[aria-label="Language"]');
    const bounds = (await header.boundingBox())!;
    const globe = (await toggle.boundingBox())!;
    expect(globe.x + globe.width).toBeCloseTo(bounds.x + bounds.width, 0);

    await toggle.click();
    await expect(header.locator('.popup-panel')).toBeInViewport({ ratio: 1 });
    for (const name of ['English', 'Português', 'Español']) {
      const link = header.getByRole('link', { name, exact: true });
      await expect(link).toBeVisible();
      const gap = await link.evaluate((option) => {
        const flag = option.querySelector('.language-flag')!;
        const label = Array.from(option.childNodes).find(
          (node) => node.nodeType === Node.TEXT_NODE,
        )!;
        const range = document.createRange();
        range.selectNodeContents(label);
        return range.getBoundingClientRect().left - flag.getBoundingClientRect().right;
      });
      expect(gap, name).toBeGreaterThan(0);
    }
  });
}

test('a localized landing starts the preference and ordinary home visits preserve it', async ({
  page,
}) => {
  const workspaceLink = page.locator('.public-header a[href="/inbox"]');
  await page.goto('/pt-br');
  await workspaceLink.click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');

  await page.goto('/');
  await workspaceLink.click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');

  await page.goto('/');
  await page.locator('.language-switch summary').click();
  await page.getByRole('link', { name: 'English', exact: true }).click();
  await workspaceLink.click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
});

test('the guides list shows only editions in the selected language', async ({ page }) => {
  await page.goto('/pt-br', { waitUntil: 'domcontentloaded' });
  await page.getByRole('link', { name: 'Guias', exact: true }).click();
  await expect(page).toHaveURL(/\/guides$/);

  const main = page.getByRole('main');
  const menu = page.getByLabel(/^(Language|Idioma)$/);
  for (const [locale, key, name] of [
    ['pt-BR'],
    ['en', 'ArrowDown', 'English'],
    ['es', 'ArrowUp', 'Español'],
  ]) {
    if (key) {
      await menu.press(key);
      const option = page.getByRole('button', { name, exact: true });
      await expect(option).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(menu).toBeFocused();
      await expect(option).toBeHidden();
    }
    await expect(page.locator('html')).toHaveAttribute('lang', locale);
    await expect(main.locator(`h2 a[hreflang="${locale}"]`).first()).toBeVisible();
    await expect(main.locator(`a[hreflang]:not([hreflang="${locale}"])`)).toHaveCount(0);
  }
  await expect(page).toHaveURL(/\/guides$/);
  await page.goto('/guides/remote-jobs-from-brazil');
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');
  await menu.press('Enter');
  await expect(page.getByRole('link', { name: 'Português', exact: true })).toHaveAttribute(
    'aria-current',
    'page',
  );
  await page.getByRole('link', { name: 'Todos os guias' }).click();
  await expect(page.getByRole('heading', { name: 'Guías', exact: true })).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
  await menu.press('Enter');
  await expect(page.getByRole('button', { name: 'Español', exact: true })).toHaveAttribute(
    'aria-current',
    'true',
  );
});

test('localized landings link to the remote guides and the Brazil employer list', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const campaign = 'utm_source=linkedin&utm_content=eligibility';
  await page.goto(`/es?${campaign}`);
  await page.getByRole('link', { name: 'Encuentra empleos remotos desde Latinoamérica' }).click();
  await expect(page).toHaveURL(`/guides/empleos-remotos-internacionales?${campaign}`);
  await expect(
    page.getByRole('heading', { name: 'Ejemplos desde México, Colombia y Argentina' }),
  ).toBeVisible();

  await page.goto(`/pt-br?${campaign}`);
  await page.getByRole('link', { name: 'Encontre vagas remotas do Brasil' }).click();
  await page
    .getByRole('link', { name: 'Veja empresas de fora com vagas remotas para quem mora no Brasil' })
    .click();
  await expect(page).toHaveURL(`/guides/empresas-estrangeiras-que-contratam-no-brasil?${campaign}`);
  await expect(page.getByRole('table').getByRole('row')).toHaveCount(11);
  await expect(page.getByRole('link', { name: 'Customer Success LATAM' })).toHaveAttribute(
    'href',
    'https://job-boards.greenhouse.io/gitlab/jobs/8931337002',
  );
  await page
    .getByRole('link', {
      name: 'Aprenda a identificar vagas remotas que aceitam quem mora no Brasil',
    })
    .click();
  await expect(page).toHaveURL(`/guides/remote-jobs-from-brazil?${campaign}#real-examples`);
});
