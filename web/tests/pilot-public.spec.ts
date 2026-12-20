import { expect, test } from '@playwright/test';
import { guidePaths } from './pilot';

test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test('search crawlers can read the public pages and sitemap without a session', async ({
  request,
}) => {
  const options = { maxRedirects: 0, headers: { 'User-Agent': 'Googlebot' } };
  const origin = 'https://rolewatch.app';
  const robots = await request.get('/robots.txt', options);
  expect(robots.status()).toBe(200);
  expect(robots.headers()['content-type']).toContain('text/plain');
  expect(await robots.text()).toContain('Sitemap: https://rolewatch.app/sitemap.xml');

  const sitemap = await request.get('/sitemap.xml', options);
  expect(sitemap.status()).toBe(200);
  expect(sitemap.headers()['content-type']).toContain('xml');
  const urls = await sitemap.text();
  expect(urls).toContain('<loc>https://rolewatch.app/</loc>');
  for (const path of ['/pt-br', '/es', '/guides', ...Object.values(guidePaths)]) {
    expect(urls).toContain(`<loc>${origin}${path}</loc>`);
  }
  expect(urls).not.toMatch(/\/sign-in|\/inbox|utm_source/);

  const landing = await request.get('/?utm_source=linkedin', options);
  const html = await landing.text();
  expect(html.match(/<link rel="canonical" href="([^"]+)"/)?.[1]).toMatch(
    /^https:\/\/rolewatch\.app\/?$/,
  );
  expect(html).toContain('name="google-site-verification"');
  expect(html).toContain('name="msvalidate.01"');
  expect(html).toContain('"@type":"WebSite"');
  expect(html).toMatch(/hreflang="pt-BR" href="https:\/\/rolewatch\.app\/pt-br"/i);

  for (const [path, label] of [
    ['/pt-br', 'Pedir um convite'],
    ['/es', 'Solicitar una invitación'],
  ]) {
    const localizedLanding = await request.get(`${path}?utm_source=linkedin`, options);
    expect(localizedLanding.status()).toBe(200);
    const localizedHtml = await localizedLanding.text();
    expect(localizedHtml).toMatch(/hreflang="en" href="https:\/\/rolewatch\.app\/?"/i);
    expect(localizedHtml).toContain(`rel="canonical" href="${origin}${path}"`);
    expect(localizedHtml).toContain(label);
    expect(localizedHtml).toContain('/sign-in?request=invite&amp;utm_source=linkedin');
  }

  const index = await request.get('/guides', options);
  expect(index.status()).toBe(200);
  expect(await index.text()).toContain(`rel="canonical" href="${origin}/guides"`);

  for (const [language, path] of Object.entries(guidePaths)) {
    const guide = await request.get(`${path}?utm_source=linkedin`, options);
    expect(guide.status()).toBe(200);
    const body = await guide.text();
    expect(body).toContain(`rel="canonical" href="${origin}${path}"`);
    for (const [locale, alternate] of Object.entries({
      ...guidePaths,
      'x-default': guidePaths.en,
    })) {
      expect(body.toLowerCase()).toContain(
        `rel="alternate" hreflang="${locale.toLowerCase()}" href="${origin}${alternate}"`,
      );
    }
    expect(body).toMatch(new RegExp(`<article[^>]+lang="${language}"`));
    expect(body).toContain('"@type":"Article"');
    expect(body).toContain(`"inLanguage":"${language}"`);
    expect(body).toContain(`"mainEntityOfPage":"${origin}${path}"`);
    expect(body).toMatch(/"datePublished":"\d{4}-\d{2}-\d{2}"/);
    for (const section of ['location-examples', 'before-applying', 'search-remote']) {
      expect(body).toContain(`<h2 id="${section}">`);
    }
  }
  expect((await request.get('/guides/unknown-guide', options)).status()).toBe(404);
  expect(await (await request.get(guidePaths['pt-BR'], options)).text()).toContain(
    'href="/pt-br?utm_source=guide"',
  );
  const crawler = await request.get('/crawler', options);
  expect(await crawler.text()).toContain('rolewatch (+https://rolewatch.app/crawler)');
  // Bot verifiers read the key directory without a session; tests run with signing off.
  const keys = await request.get('/.well-known/http-message-signatures-directory', options);
  expect(keys.status()).toBe(404);
  const entry = await request.get('/sign-in?request=invite', options);
  expect(await entry.text()).toContain('name="robots" content="noindex');
});

test('public entry works on mobile and in short desktop windows', async ({ page }) => {
  await page.goto('/');
  const footer = page.getByRole('navigation', { name: 'Footer' });
  const github = footer.getByRole('link', { name: 'Rolewatch on GitHub' });
  await expect(github).toHaveAttribute('href', 'https://github.com/pedroheyerdahl/rolewatch');
  await expect(github.locator('svg')).toBeVisible();
  await expect(footer.getByRole('link', { name: 'Contact' })).toHaveAttribute('href', '/contact');
  await footer.getByRole('link', { name: 'Privacy' }).click();
  await expect(page.getByRole('heading', { name: 'Privacy', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Product feedback' })).toContainText(
    'You can send feedback without an account.',
  );
  await page.getByRole('link', { name: 'Contact Rolewatch' }).click();
  await expect(page.getByRole('link', { name: 'support@rolewatch.app' })).toHaveAttribute(
    'href',
    'mailto:support@rolewatch.app',
  );
  await expect(page.getByRole('link', { name: 'GitHub Issues' })).toHaveAttribute(
    'href',
    'https://github.com/pedroheyerdahl/rolewatch/issues',
  );
  await page.getByRole('banner').getByRole('link', { name: 'Rolewatch' }).click();
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute(
    'href',
    '/sign-in',
  );
  await expect(page.getByRole('link', { name: 'Sign up', exact: true })).toHaveCount(0);
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
  await expect(
    page.getByRole('complementary', { name: 'Don’t let your next job fly under the radar.' }),
  ).toBeHidden();
  await expect(page.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute(
    'href',
    '/auth/start?provider=google',
  );
  for (const label of ['Google', 'Microsoft', 'LinkedIn', 'Apple']) {
    await expect(
      page.getByRole('link', { name: `Continue with ${label}` }).locator('img'),
    ).toBeVisible();
  }
  await expect(page.getByText('or', { exact: true })).toBeVisible();
  await expect(page.getByText('Rolewatch is invite-only during beta.')).toBeVisible();
  await expect(page.getByRole('complementary', { name: 'Beta', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'About Rolewatch' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const centerOffset = await page.getByRole('main').evaluate((main) => {
    const { top, bottom } = main.getBoundingClientRect();
    const headerBottom = document.querySelector('header')!.getBoundingClientRect().bottom;
    return Math.abs((top + bottom) / 2 - (headerBottom + innerHeight) / 2);
  });
  expect(centerOffset, 'sign-in content is centered below the header').toBeLessThanOrEqual(2);
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await expect(page.getByRole('link', { name: 'Privacy notice' })).toHaveAttribute(
    'href',
    '/privacy',
  );
  const email = await page.getByRole('textbox', { name: 'Email address' }).boundingBox();
  const submit = await page.getByRole('button', { name: 'Submit request' }).boundingBox();
  expect(submit!.y - (email!.y + email!.height)).toBeGreaterThanOrEqual(12);
  await page.goto('/auth/callback?code=untrusted&state=untrusted');
  await expect(page.getByRole('alert').filter({ hasText: 'couldn’t sign you in' })).toBeVisible();
  await page.goto('/sign-in?problem=invite');
  await expect(page.getByRole('main').getByRole('alert')).toContainText(
    'Use the email address that received your Rolewatch invitation.',
  );

  await page.setViewportSize({ width: 1280, height: 360 });
  await expect(
    page.getByRole('complementary', { name: 'Don’t let your next job fly under the radar.' }),
  ).toBeHidden();
  await expect(page.getByRole('link', { name: 'Continue with email' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(1280);
});

test('desktop signup radar reveals seven jobs and respects reduced motion', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto('/sign-in?mode=invite');
  await expect(page.getByRole('heading', { name: 'Sign up for Rolewatch' })).toBeVisible();

  const preview = page.getByRole('complementary', {
    name: 'Don’t let your next job fly under the radar.',
  });
  const pause = preview.getByRole('checkbox', { name: 'Pause animation' });
  const beam = preview.locator('.sign-in-radar-sweep');
  const animationCount = () =>
    preview.evaluate((panel) => panel.getAnimations({ subtree: true }).length);
  const hitTimes = () =>
    preview
      .getByRole('listitem')
      .evaluateAll((openings) =>
        openings.map((opening) => opening.getAnimations()[0].effect!.getTiming().delay!),
      );

  await expect(preview).toBeVisible();
  await expect(pause).toHaveCount(0);
  await test.step('Sweep from the top-right corner and reveal each job before going quiet', async () => {
    await expect(preview.getByRole('listitem').locator('strong')).toHaveText([
      'Operations Manager',
      'Product Designer',
      'Backend Engineer',
      'Customer Support Specialist',
      'Data Analyst',
      'Marketing Manager',
      'Recruiter',
    ]);
    const radar = (await preview.locator('.sign-in-radar').boundingBox())!;
    const panel = (await preview.boundingBox())!;
    expect(radar.y).toBe(panel.y);
    expect(radar.x + radar.width).toBe(panel.x + panel.width);

    const opacitiesAt = (time: number) =>
      preview.evaluate((panel, time) => {
        for (const animation of panel.getAnimations({ subtree: true })) {
          animation.pause();
          animation.currentTime = time;
        }
        return Array.from(panel.querySelectorAll('.sign-in-radar-sweep, li'), (element) =>
          Number(getComputedStyle(element).opacity),
        );
      }, time);

    const initialHits = await hitTimes();
    const orderedHits = initialHits.toSorted((left, right) => left - right);
    expect(initialHits.at(-1)).toBeGreaterThan(Math.max(...initialHits.slice(0, -1)));
    const gaps = orderedHits.slice(1).map((time, index) => time - orderedHits[index]);
    expect(Math.max(...gaps) - Math.min(...gaps)).toBeGreaterThan(300);
    for (const [index, hit] of initialHits.entries()) {
      const beforeHit = await opacitiesAt(hit - 50);
      expect(beforeHit[index + 1]).toBe(0);
      const afterHit = await opacitiesAt(hit + 550);
      expect(afterHit[index + 1]).toBe(1);
    }
    for (const time of [630, 6624]) {
      const [opacity] = await opacitiesAt(time);
      expect(opacity).toBeGreaterThan(0.3);
      expect(opacity).toBeLessThan(0.7);
    }
    expect(await opacitiesAt(11_900)).toEqual([0, 0, 0, 0, 0, 0, 0, 0]);

    await beam.evaluate((element) => {
      for (const animation of element.getAnimations()) animation.play();
    });
    await expect.poll(hitTimes).not.toEqual(initialHits);
    const nextHits = await hitTimes();
    expect(nextHits.at(-1)).toBeGreaterThan(Math.max(...nextHits.slice(0, -1)));
  });

  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(beam).toBeHidden();
  for (const opening of await preview.getByRole('listitem').all()) {
    await expect(opening).toHaveCSS('opacity', '1');
  }
  expect(await animationCount()).toBe(0);

  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto('/sign-in');
  await expect(page.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
  await expect(preview).toBeVisible();
  await expect(pause).toHaveCount(0);

  for (const [width, height] of [
    [1280, 720],
    [1440, 900],
    [1920, 1080],
  ]) {
    await page.setViewportSize({ width, height });
    await expect(preview.getByRole('heading')).toBeInViewport({ ratio: 1 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollHeight))
      .toBe(height);
  }

  await page.setViewportSize({ width: 1280, height: 440 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const spaceAboveHeadline = await preview.evaluate((panel) => {
    const headlineTop = panel.querySelector('h2')!.getBoundingClientRect().top;
    const labelBottoms = Array.from(
      panel.querySelectorAll('.sign-in-radar-tag'),
      (label) => label.getBoundingClientRect().bottom,
    );
    return headlineTop - Math.max(...labelBottoms);
  });
  expect(spaceAboveHeadline).toBeGreaterThanOrEqual(0);
});
