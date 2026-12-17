import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { chooseOption } from './choose-option';

const unconfiguredOrigin = process.env.ROLEWATCH_TEST_UNCONFIGURED_URL;
test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

const guidePaths = {
  en: '/guides/remote-jobs-from-your-country',
  'pt-BR': '/guides/remote-jobs-from-brazil',
  es: '/guides/empleos-remotos-internacionales',
};

test('pilot protects private pages and APIs before any browser session', async ({
  request,
  baseURL,
}) => {
  for (const path of ['/inbox', '/stats', '/settings', '/admin', '/admin/feedback']) {
    const workspace = await request.get(path, { maxRedirects: 0 });
    expect(workspace.status()).toBe(307);
    expect(new URL(workspace.headers().location, workspace.url()).pathname).toBe('/sign-in');
    expect(workspace.headers()['cache-control']).toContain('no-store');
  }

  for (const path of ['/api/profile', '/api/session/access', '/api/admin/workspaces']) {
    const response = await request.get(path, {
      headers: {
        Authorization: 'Bearer untrusted',
        'x-workos-session': 'untrusted',
        'x-workos-middleware': 'true',
      },
    });
    expect(response.status()).toBe(401);
    expect(response.headers()['cache-control']).toContain('no-store');
  }
  const upload = await request.post('/api/profile/resume/preview', {
    headers: { Origin: new URL(baseURL!).origin, 'Content-Type': 'text/plain' },
    data: 'Résumé text',
  });
  expect(upload.status()).toBe(401);
  const clip = '/landing/light-desktop.mp4';
  for (const path of [
    '/inbox',
    '/auth/callback',
    '/privacy',
    '/contact',
    '/api/profile/resume/preview',
    clip,
  ]) {
    const response = await request.post(path, { headers: { Origin: 'https://other.example' } });
    expect(response.status()).toBe(403);
  }
  const video = await request.get(clip, { headers: { Range: 'bytes=0-31' }, maxRedirects: 0 });
  expect(video.status()).toBe(206);
  expect(video.headers()['content-type']).toBe('video/mp4');

  const icon = await request.get('/icon.svg', { maxRedirects: 0 });
  expect(icon.status()).toBe(200);
  expect(icon.headers()['content-type']).toContain('image/svg+xml');
});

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

async function signIn(page: Page) {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  await page.getByRole('link', { name: 'Continue with Google' }).click();
  await page.getByRole('button', { name: 'Continue as Pilot Tester' }).click();
  await expect(page).toHaveURL('/inbox');
}

test('signed-out visitors can retry feedback from Contact and admins receive it once', async ({
  page,
}) => {
  const message = `The remote jobs guide could explain <strong>international applicants</strong>. ${Date.now()}`;
  await page.goto(guidePaths.en);
  await expect(page.getByRole('complementary', { name: 'Beta', exact: true })).toHaveCount(0);
  await page.goto('/contact');
  const feedback = page.getByRole('region', { name: 'Bugs and feedback' });
  await feedback.getByRole('button', { name: 'Send feedback' }).click();
  await feedback.getByRole('textbox').fill(message);
  await page.route(
    '**/contact',
    async (route) => {
      await route.fetch();
      await route.abort();
    },
    { times: 1 },
  );
  await feedback.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(feedback.getByRole('alert')).toContainText('Try again.');
  await feedback.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(feedback.getByRole('status')).toHaveText('Thanks, we got your feedback.');
  await expect(page).toHaveURL('/contact');
  expect((await page.request.get('/api/admin/product-feedback')).status()).toBe(401);

  await signIn(page);
  await page.goto('/admin');
  const feedbackLink = page.getByRole('link', { name: /^User feedback [1-9]\d* new$/ });
  await expect(feedbackLink).toBeVisible();
  await expect(page.getByText(message, { exact: true })).toHaveCount(0);
  await feedbackLink.click();
  await expect(page).toHaveURL('/admin/feedback');
  await expect(page.getByText(message, { exact: true })).toHaveCount(1);
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Admin', exact: true })).toHaveAttribute(
    'aria-current',
    'page',
  );
  await page.keyboard.press('Escape');
  await page.getByRole('link', { name: 'Overview', exact: true }).click();
  await expect(page.getByRole('link', { name: 'User feedback 0', exact: true })).toBeVisible();
});

test('feedback distinguishes a failed refresh from an empty inbox', async ({ page }) => {
  await signIn(page);
  const now = Date.now();
  await page.clock.setFixedTime(now);
  let unavailable = false;
  await page.route('**/api/admin/product-feedback', (route) =>
    unavailable
      ? route.fulfill({ status: 503, json: {} })
      : route.fulfill({ json: { entries: [], next_before: null, new_count: 0 } }),
  );
  await page.goto('/admin');
  const emptyLink = page.getByRole('link', { name: 'User feedback 0', exact: true });
  await expect(emptyLink).toBeVisible();

  unavailable = true;
  await page.clock.setFixedTime(now + 60_000);
  await emptyLink.click();
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load product feedback.' });
  await expect(alert).toBeVisible();
  const emptyMessage = page.getByText('No messages yet.', { exact: true });
  await expect(emptyMessage).toHaveCount(0);

  await page.getByRole('link', { name: 'Overview', exact: true }).click();
  await expect(page).toHaveURL('/admin');
  const feedbackLink = page.getByRole('link', { name: /^User feedback/ });
  unavailable = false;
  await feedbackLink.click();
  await expect(emptyMessage).toBeVisible();
});

test('retrying a feedback refresh loads the latest messages', async ({ page }) => {
  await signIn(page);
  let latestMessage = 'Previously received';
  let failLatest = false;
  await page.route('**/api/admin/product-feedback/seen', (route) =>
    route.fulfill({ json: { new_count: 0 } }),
  );
  await page.route('**/api/admin/product-feedback*', async (route) => {
    const older = new URL(route.request().url()).searchParams.has('before');
    if (failLatest && !older) return route.fulfill({ status: 503, json: {} });
    const received_at = '2026-12-07T12:00:00Z';
    return route.fulfill({
      json: {
        entries: older
          ? [{ id: 1, message: 'Older feedback', received_at }]
          : Array.from({ length: 25 }, (_, index) => ({
              id: 26 - index,
              message: index === 0 ? latestMessage : `Feedback ${index}`,
              received_at,
            })),
        next_before: older ? null : 2,
        new_count: 26,
      },
    });
  });
  await page.goto('/admin');
  await page.getByRole('link', { name: 'User feedback 26 new', exact: true }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
  failLatest = true;
  await page.reload();
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load product feedback.' });
  await expect(alert).toBeVisible();
  failLatest = false;
  latestMessage = 'New feedback since the last refresh';
  await alert.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Older messages' }).click();
  await expect(page.getByText('Older feedback', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Newer messages' }).click();
  await expect(page.getByText(latestMessage, { exact: true })).toBeVisible();
});

test('a direct visit to Admin can retry the workspace queue counts', async ({ page }) => {
  await signIn(page);
  let unavailable = true;
  await page.route('**/api/jobs/metadata?scope=queues', (route) =>
    unavailable
      ? route.fulfill({ status: 502, json: { detail: 'Rolewatch API is unavailable' } })
      : route.fulfill({ json: { totals: { review: 12 } } }),
  );
  await page.goto('/admin');
  const alert = page.getByRole('alert').filter({ hasText: 'Couldn’t load inbox counts.' });
  await expect(alert).toBeVisible();
  unavailable = false;
  await alert.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(alert).toBeHidden();
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Job inbox 12', exact: true })).toBeVisible();
});

test.describe('desktop Google signup', () => {
  test.use({ isMobile: false, hasTouch: false, viewport: { width: 1280, height: 860 } });

  test('keeps the Google chooser and hosted verification in the same tab', async ({ page }) => {
    await page.context().setExtraHTTPHeaders({ 'x-fixture-auth': 'verify-google' });
    await page.goto('/auth/start?mode=sign-up');
    await page.getByRole('link', { name: 'Continue with Google' }).click({ noWaitAfter: true });
    const chooseAccount = page.getByRole('button', { name: 'Continue as Pilot Tester' });
    await expect(chooseAccount).toBeVisible();
    const hosted = page.waitForRequest((request) => {
      const url = new URL(request.url());
      return (
        url.pathname === '/user_management/authorize' &&
        url.searchParams.get('provider') === 'authkit'
      );
    });
    await chooseAccount.click();
    expect(new URL((await hosted).url()).searchParams.get('screen_hint')).toBe('sign-in');
    await page.getByRole('button', { name: 'Verify email' }).click();
    await expect(page).toHaveURL('/inbox');
    expect(page.context().pages()).toEqual([page]);
    expect(
      (await page.context().cookies()).some((cookie) => cookie.name.includes('rolewatch.')),
    ).toBe(false);
  });
});

test('an invitation opens Rolewatch with the configured sign-up methods', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await expect(page).toHaveURL('/sign-in?mode=invite');
  await expect(page.getByText('Rolewatch is invite-only during beta.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Request an invite' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Privacy notice' })).toHaveAttribute(
    'href',
    '/privacy',
  );
  await expect(page.getByLabel('Confirm password')).toBeVisible();
  await expect(page.getByText('or', { exact: true })).toBeVisible();
  for (const [label, provider] of [
    ['Google', 'GoogleOAuth'],
    ['Microsoft', 'MicrosoftOAuth'],
    ['LinkedIn', 'LinkedInOAuth'],
    ['Apple', 'AppleOAuth'],
  ]) {
    const link = page.getByRole('link', { name: `Continue with ${label}` });
    await link.locator('img').evaluate((image: HTMLImageElement) => image.decode());
    const href = await link.getAttribute('href');
    const start = await page.request.get(href!, { maxRedirects: 0 });
    const authorization = new URL(start.headers().location).searchParams;
    expect(authorization.get('provider')).toBe(provider);
    expect(authorization.get('screen_hint')).toBeNull();
  }
});

test('an existing user can sign in with email and return to sign-in after logout', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  await page.getByRole('link', { name: 'Continue with email' }).click();
  await expect(page.getByLabel('Email address')).toHaveValue('pilot@example.test');
  const password = page.getByLabel('Password');
  const submit = page.getByRole('button', { name: 'Sign in', exact: true });
  await password.fill('Incorrect password');
  await submit.click();
  await expect(page.getByRole('alert')).toBeVisible();
  await password.fill('Fixture password 74!');
  await submit.click();
  await expect(page).toHaveURL('/inbox');
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  const account = page.getByRole('dialog', { name: 'Menu' }).getByRole('region', {
    name: 'Account',
  });
  await expect(account.getByText('pilot@example.test')).toBeVisible();
  await account.getByRole('button', { name: 'Log out' }).click();
  await expect(page).toHaveURL('/sign-in');
  await expect(page.getByRole('link', { name: 'Continue with email' })).toBeVisible();
});

test('limits concurrent résumé previews while serving other requests', async ({ page }) => {
  await signIn(page);
  const origin = new URL(page.url()).origin;
  const preview = (client: number) =>
    page.request.post('/api/profile/resume/preview', {
      headers: { Origin: origin, 'Content-Type': 'text/plain', 'X-Real-IP': `192.0.2.${client}` },
      data: 'Résumé text',
    });

  const sameClient = Promise.all(Array.from({ length: 5 }, () => preview(1)));
  expect((await page.request.get('/api/session/access')).status()).toBe(200);
  const uploads = await sameClient;
  expect(uploads.map((response) => response.status()).sort()).toEqual([200, 200, 200, 200, 429]);
  expect(await uploads.find((response) => response.ok())?.json()).toEqual({
    preview: 'Résumé text',
  });
  expect(await uploads.find((response) => response.status() === 429)?.json()).toEqual({
    detail: 'Too many résumé uploads are in progress. Try again shortly.',
  });

  const allClients = await Promise.all(Array.from({ length: 17 }, (_, i) => preview(i + 1)));
  expect(allClients.map((response) => response.status()).sort()).toEqual([
    ...Array(16).fill(200),
    429,
  ]);
});

test('a new hosted password user finishes registration on Rolewatch', async ({ page }) => {
  await page.goto('/sign-in');
  await page.getByRole('link', { name: 'Continue with email' }).click();
  await page.getByLabel('Email address').fill('hosted@example.test');
  await page.getByLabel('Password').fill('Fixture password 74!');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page).toHaveURL('/sign-in?mode=invite&problem=password-confirmation');
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  expect((await page.context().cookies()).some((cookie) => cookie.name === 'wos-session')).toBe(
    false,
  );
  await fillSignupDetails(page, 'hosted@example.test');
  await submitSignupPasswords(page, 'Different password', 'Fixture password 74!');
  await expect(page.getByRole('main').getByRole('alert')).toHaveText('Passwords must match.');
  await submitSignupPasswords(page);
  await expect(page).toHaveURL('/inbox');
});

async function fillSignupDetails(page: Page, email: string) {
  await page.getByLabel('First name').fill('Pilot');
  await page.getByLabel('Last name').fill('Tester');
  await page.getByLabel('Email address').fill(email);
}

async function submitSignupPasswords(
  page: Page,
  password = 'Fixture password 74!',
  confirmation = password,
) {
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByLabel('Confirm password').fill(confirmation);
  await page.getByRole('button', { name: 'Create account' }).click();
}

async function landingEvents(page: Page) {
  await page.addInitScript(() => {
    window.umami = {
      track(event) {
        const events = JSON.parse(sessionStorage.getItem('analytics-events') ?? '[]');
        sessionStorage.setItem('analytics-events', JSON.stringify([...events, event]));
      },
    };
  });
  return () => page.evaluate(() => JSON.parse(sessionStorage.getItem('analytics-events') ?? '[]'));
}

async function captureUmami(
  context: BrowserContext,
  capture: (event: {
    name?: string;
    url: string;
    data?: { guide: string };
  }) => void | Promise<void>,
) {
  await context.route('https://cloud.umami.is/script.js', (route) => route.abort());
  await context.route('https://gateway.umami.is/api/send', async (route) => {
    if (route.request().method() === 'POST') await capture(route.request().postDataJSON().payload);
    await route.fulfill({
      headers: {
        'access-control-allow-origin': '*',
        'access-control-allow-headers': 'content-type',
      },
      json: {},
    });
  });
}

test.describe('open signup', () => {
  test.use({ baseURL: process.env.ROLEWATCH_TEST_OPEN_SIGNUP_URL ?? '' });

  test('a Google Ads guide visit reports one verified signup outside the workspace', async ({
    page,
    context,
  }) => {
    const tagPages: string[] = [];
    const conversions: unknown[] = [];
    await context.exposeBinding('captureGoogleSignup', (_source, event) => conversions.push(event));
    await context.route('https://www.googletagmanager.com/gtag/js?**', async (route) => {
      tagPages.push(new URL(route.request().frame().url()).pathname);
      await route.fulfill({
        contentType: 'text/javascript',
        body: `for (const [command, name, options] of window.dataLayer) {
          if (command === 'event' && name === 'conversion') {
            window.captureGoogleSignup({ path: location.pathname, destination: options.send_to });
            options.event_callback?.();
          }
        }`,
      });
    });
    await captureUmami(context, () => {});

    await page.goto('/');
    await page.goto(`${guidePaths['pt-BR']}?utm_source=google_ads_br&gclid=fixture-click`);
    await expect.poll(() => tagPages).toEqual([guidePaths['pt-BR']]);
    await page.getByRole('link', { name: 'Buscar vagas com o Rolewatch' }).first().click();
    await fillSignupDetails(page, `google-signup-${Date.now()}@example.test`);
    expect(await page.evaluate(() => 'dataLayer' in window)).toBe(false);
    await submitSignupPasswords(page);
    await page.getByLabel('Verification code').fill('123456');
    expect(conversions).toHaveLength(0);
    await page.getByRole('button', { name: 'Verify email' }).click();
    await expect(page).toHaveURL('/inbox');
    await page.reload();
    await expect(page).toHaveURL('/inbox');
    expect(await page.evaluate(() => 'dataLayer' in window)).toBe(false);
    expect(conversions).toEqual([
      { path: '/auth/signup-conversion', destination: 'AW-123456789/fixture-signup' },
    ]);
    expect(tagPages).toEqual([guidePaths['pt-BR'], '/auth/signup-conversion']);
  });

  test('a visitor previews their best matches and signs up with their answers', async ({
    page,
    context,
  }) => {
    await context.route('https://challenges.cloudflare.com/turnstile/v0/api.js*', (route) =>
      route.fulfill({
        contentType: 'text/javascript',
        // Cloudflare's test secret accepts this dummy token.
        body: `window.turnstile = {
          render(box, options) { options.callback('XXXX.DUMMY.TOKEN.XXXX'); return 'widget'; },
          reset() {},
        };`,
      }),
    );
    const attempts: unknown[] = [];
    await page.route('**/preview/matches', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      attempts.push(route.request().postDataJSON().answers);
      if (attempts.length === 1) {
        return route.fulfill({ status: 504, contentType: 'text/html', body: 'Gateway Timeout' });
      }
      if (attempts.length === 2) {
        return route.fulfill({ status: 409, json: {} });
      }
      return route.continue();
    });
    await page.goto('/?utm_source=community');
    await page.getByRole('link', { name: 'Start my search' }).first().click();
    await expect(page).toHaveURL('/preview?utm_source=community');
    // Each step moves focus to its question once the page is interactive.
    await expect(page.getByRole('heading', { level: 1 })).toBeFocused();
    await page.getByRole('button', { name: /Start from my résumé/ }).click();
    await page.getByLabel('Choose résumé').setInputFiles({
      name: 'resume.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('Data Engineer at Acme'),
    });
    await page.getByRole('button', { name: 'Read my résumé' }).click();
    const titles = page.getByRole('group', { name: 'Job titles' });
    await expect(titles.getByRole('button', { name: /^Remove / })).toHaveCount(4);
    await titles.getByRole('textbox', { name: 'Add a job title' }).fill('Data Platform Engineer');
    await titles.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(titles.getByRole('button', { name: /^Remove / })).toHaveCount(5);
    await titles.getByRole('button', { name: 'Remove Data Analyst' }).click();
    const focus = page.getByRole('group', { name: 'Skills or focus' });
    await expect(focus.getByRole('button', { name: 'Remove Python' })).toBeVisible();
    await focus.getByRole('button', { name: 'Remove SQL' }).click();
    const newFocus = focus.getByRole('textbox', { name: 'Add a skill or focus area' });
    await newFocus.fill('Build data pipelines');
    await newFocus.press('Enter');
    await newFocus.fill('dbt');
    await newFocus.press('Enter');
    await page.getByRole('button', { name: 'Continue' }).click();
    // Continue stays visible on the location step and asks for the missing country.
    await page.getByRole('button', { name: 'Continue' }).click();
    const needsCountry = page.getByText('Choose the country where you live to continue.');
    await expect(needsCountry).toBeVisible();
    await chooseOption(page.getByRole('combobox', { name: 'Country' }), 'Brazil');
    await expect(needsCountry).toBeHidden();
    await page.getByRole('button', { name: 'Continue' }).click();
    await expect(page.getByRole('heading', { name: 'How do you want to work?' })).toBeFocused();
    await expect(page.getByRole('checkbox', { name: 'Remote' })).toBeChecked();
    const hybrid = page.getByRole('checkbox', { name: 'Hybrid' });
    await hybrid.press('Space');
    await expect(hybrid).toBeChecked();
    await expect(hybrid).toBeFocused();
    await page.getByRole('button', { name: 'Continue' }).click();
    await page.getByRole('button', { name: /Back/ }).click();
    await expect(hybrid).toBeChecked();
    await page.reload();
    await expect(hybrid).toBeChecked();
    await page.getByRole('button', { name: 'Continue' }).click();
    await chooseOption(page.getByRole('combobox', { name: 'Pay currency' }), /^BRL /);
    await chooseOption(page.getByRole('combobox', { name: 'Pay period' }), 'Per month');
    const paySlider = page.getByRole('slider', { name: 'Adjust minimum pay' });
    const minimum = page.getByRole('textbox', { name: 'Minimum pay' });
    await minimum.click();
    await minimum.pressSequentially('150');
    await expect(minimum).toBeFocused();
    await expect(minimum).toHaveValue('150');
    await minimum.pressSequentially('.000');
    const showMatches = page.getByRole('button', { name: 'Show my matches' });
    await showMatches.click();
    await expect(minimum).toBeFocused();
    await expect(minimum).toHaveAttribute('aria-invalid', 'true');
    expect(attempts).toHaveLength(0);
    await minimum.fill('-100');
    await expect(minimum).toHaveAttribute('aria-invalid', 'true');
    await minimum.clear();
    await expect(minimum).not.toHaveAttribute('aria-invalid', 'true');
    await paySlider.press('Home');
    await expect(paySlider).toHaveAttribute('aria-valuetext', 'No minimum');
    await paySlider.press('ArrowRight');
    await expect(minimum).toHaveValue('500');
    await showMatches.click();
    const tryAgain = page.getByRole('button', { name: 'Try again', exact: true });
    await expect(page.getByRole('heading', { name: 'Your preview timed out.' })).toBeFocused();
    await tryAgain.click();
    await expect(
      page.getByRole('heading', { name: 'Your preview is still running.' }),
    ).toBeFocused();
    await tryAgain.click();

    await expect(page.getByRole('status')).toHaveText('Openings checked so far: 2');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Your best matches today');
    expect(attempts).toEqual([attempts[0], attempts[0], attempts[0]]);
    expect(attempts[0]).toMatchObject({ skills: ['Python', 'Build data pipelines', 'dbt'] });
    const matches = page.getByRole('listitem').filter({ has: page.getByRole('heading') });
    await expect(matches).toHaveCount(2);
    await expect(matches.first()).toContainText('Remote · Brazil · R$ 18,000 a month');
    await expect(matches.first()).toContainText(
      'Why it fits The role builds data pipelines using Python.',
    );
    await expect(matches.last()).toContainText(
      'Adjacent role The role uses SQL but focuses on analytics and reporting.',
    );
    await expect(matches.last()).toContainText(
      'Check location Lumen Freight doesn’t say clearly where it hires.',
    );
    await page.reload();
    await expect(matches).toHaveCount(2);
    const headerSignup = page.getByRole('banner').getByRole('link', { name: 'Sign up' });
    await expect(headerSignup).toHaveAttribute('href', /preview_revision=/);
    await page.getByRole('link', { name: 'Create a free account' }).click();
    await expect(page).toHaveURL(/\/sign-in/);
    await page.goBack();
    await expect(matches).toHaveCount(2);
    expect(attempts).toHaveLength(3);
    await page.getByRole('button', { name: 'Open Data Engineer after you sign up' }).click();
    await expect(
      page.getByRole('heading', {
        name: 'See all your matches and be first to know about new jobs',
      }),
    ).toBeFocused();

    // Both tabs share the signed preview cookie. The restored tab must use its own answers.
    const other = await context.newPage();
    const changed = await other.request.post('/preview/matches', {
      headers: { origin: new URL(page.url()).origin },
      data: {
        answers: { titles: ['AI Engineer'], residence: 'BR', work_arrangements: ['remote'] },
      },
    });
    expect(changed.ok()).toBe(true);
    await other.close();
    await headerSignup.click();
    await expect(
      page
        .getByRole('alert')
        .filter({ hasText: 'This preview changed. Check your answers and run it again.' }),
    ).toBeVisible();
    await expect(minimum).toHaveValue('500');
    await showMatches.click();
    await expect(matches).toHaveCount(2);
    await page.reload();
    await expect(matches).toHaveCount(2);
    await page.getByRole('link', { name: 'Create a free account' }).click();
    await expect(page).toHaveURL(
      /\/sign-in\?mode=register&utm_source=community&signup_entry=preview&preview_revision=/,
    );
    await fillSignupDetails(page, `preview-signup-${Date.now()}@example.test`);
    await submitSignupPasswords(page);
    await expect(page.getByRole('link', { name: 'Back to sign up' })).toHaveAttribute(
      'href',
      /preview_revision=/,
    );
    const duringVerification = await context.request.post('/preview/matches', {
      headers: { origin: new URL(page.url()).origin },
      data: { answers: { titles: ['Different tab'], residence: 'BR' } },
    });
    expect(duringVerification.ok()).toBe(true);
    await page.getByLabel('Verification code').fill('123456');
    await page.getByRole('button', { name: 'Verify email' }).click();
    await expect(page).toHaveURL('/preview?review=1');
    await expect(minimum).toHaveValue('500');
    await showMatches.click();
    await page.getByRole('button', { name: 'Continue without my résumé' }).click();
    await expect(matches).toHaveCount(2);
    await page.getByRole('button', { name: 'Save my search preferences' }).click();
    await expect(page).toHaveURL('/inbox');
    const claimed = await page.request.get('/api/guest-preview/claim');
    expect(await claimed.json()).toMatchObject({
      titles: ['Data Engineer', 'Analytics Engineer', 'Data Lead', 'Data Platform Engineer'],
      skills: ['Python', 'Build data pipelines', 'dbt'],
      residence: 'BR',
      work_arrangements: ['remote', 'hybrid'],
      pay_currency: 'BRL',
      pay_period: 'monthly',
      salary_minimum: 6000,
    });
  });

  test('the daily budget screen reloads to the saved answers after midnight', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-16T23:58:00Z'));
    let full = true;
    await page.route('**/preview/matches', (route) =>
      route.request().method() === 'POST'
        ? route.fulfill({ json: full ? { full: true } : { matches: [] } })
        : route.continue(),
    );
    await page.goto('/preview');
    await page.getByRole('button', { name: /Start with job titles/ }).click();
    const title = page.getByRole('textbox', { name: 'Add a job title' });
    await title.fill('AI Engineer');
    await title.press('Enter');
    const next = page.getByRole('button', { name: 'Continue' });
    await next.click();
    await chooseOption(page.getByRole('combobox', { name: 'Country' }), 'Brazil');
    await next.click();
    await next.click();
    const show = page.getByRole('button', { name: 'Show my matches' });
    await show.click();
    await expect(page.getByRole('heading', { name: 'Previews are full for today' })).toBeVisible();
    await page.clock.setFixedTime(new Date('2026-12-17T00:01:00Z'));
    full = false;
    await page.reload();
    await show.click();
    await expect(page.getByRole('heading', { name: 'Nothing fits closely yet' })).toBeVisible();
  });

  test('signup carries preview answers when the match response is lost', async ({
    page,
    baseURL,
  }) => {
    const answers = {
      titles: ['Preview response lost'],
      residence: 'BR',
      work_arrangements: ['remote'],
    };
    const origin = new URL(baseURL!).origin;
    const prepared = await page.request.put('/preview/matches', { headers: { origin } });
    expect(prepared.status()).toBe(204);
    expect(prepared.headers()['set-cookie']).toContain('rolewatch-preview=');
    const revision = crypto.randomUUID();
    const post = (data: typeof answers) =>
      page.request.post('/preview/matches', {
        data: { answers: data, revision },
        headers: {
          origin,
          accept: 'application/x-ndjson',
          'x-turnstile-token': 'XXXX.DUMMY.TOKEN.XXXX',
        },
      });
    const expired = await post({ ...answers, titles: ['Expired preview fixture'] });
    expect(expired.status()).toBe(410);
    expect(expired.headers()['set-cookie']).toContain('rolewatch-preview=');
    const preview = await post(answers);
    expect(preview.status()).toBe(502);

    await page.goto(`/sign-in?mode=register&signup_entry=preview&preview_revision=${revision}`);
    await fillSignupDetails(page, `preview-lost-response-${Date.now()}@example.test`);
    await submitSignupPasswords(page);
    await page.getByLabel('Verification code').fill('123456');
    await page.getByRole('button', { name: 'Verify email' }).click();
    await expect(page).toHaveURL('/inbox');
    const claimed = await page.request.get('/api/guest-preview/claim');
    expect(await claimed.json()).toMatchObject(answers);
  });

  test('switches to Portuguese and records the verified signup once', async ({ page, context }) => {
    const events = await landingEvents(page);
    const conversions: unknown[] = [];
    await captureUmami(context, (event) => {
      conversions.push(event);
    });

    await page.setViewportSize({ width: 320, height: 720 });
    const campaign = '?utm_source=community&utm_campaign=launch';
    await page.goto(`/${campaign}&unrelated=ignored`);
    await expect(page.getByRole('complementary', { name: 'Public beta' })).toHaveCount(0);
    await page.locator('summary[aria-label="Language"]').press('Enter');
    await expect(page).toHaveURL(`/${campaign}&unrelated=ignored`);
    await page.getByRole('link', { name: 'Español', exact: true }).click();
    await expect(page).toHaveURL(`/es${campaign}`);
    await expect(page.locator('html')).toHaveAttribute('lang', 'es');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(
      'Dedica menos tiempo a buscar empleo.',
    );
    const language = page.locator('summary[aria-label="Idioma"]');
    await language.click();
    await page.getByRole('link', { name: 'Português', exact: true }).click();
    await expect(page).toHaveURL(`/pt-br${campaign}`);
    await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');
    await language.press('Enter');
    const english = page.getByRole('link', { name: 'English', exact: true });
    await expect(english).toHaveAttribute('href', `/${campaign}`);
    await english.press('Escape');
    await expect(language).toBeFocused();
    await expect(english).toBeHidden();

    await expect
      .poll(() =>
        page.evaluate((campaign) => {
          const filter = Reflect.get(window, 'umamiFilterLanding');
          return ['/', '/pt-br', '/es', '/inbox'].map(
            (path) =>
              filter?.('event', { url: `${path}${campaign}&unrelated=ignored#details` })?.url ??
              null,
          );
        }, campaign),
      )
      .toEqual([
        new URL(`/${campaign}`, page.url()).href,
        new URL(`/pt-br${campaign}`, page.url()).href,
        new URL(`/es${campaign}`, page.url()).href,
        null,
      ]);
    await page.getByRole('link', { name: 'Começar minha busca' }).first().click();
    await expect(page).toHaveURL('/preview?utm_source=community&utm_campaign=launch');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(
      'Veja as melhores vagas de hoje para você',
    );
    expect(await events()).toEqual(['preview-cta-clicked']);

    const guidesCampaign = '?utm_source=community&utm_campaign=guide-index';
    await page.goto(`/pt-br${guidesCampaign}`);
    await page
      .getByRole('navigation', { name: 'Rodapé' })
      .getByRole('link', { name: 'Guias' })
      .click();
    await expect(page).toHaveURL(`/guides${guidesCampaign}`);
    await page.getByRole('banner').getByRole('link', { name: 'Criar conta' }).click();
    await expect(page).toHaveURL(
      '/sign-in?mode=register&utm_source=community&utm_campaign=guide-index',
    );
    await page.getByLabel('Nome', { exact: true }).fill('Pilot');
    await page.getByLabel('Sobrenome').fill('Tester');
    await page.getByLabel('Email', { exact: true }).fill(`open-signup-${Date.now()}@example.test`);
    await page.getByLabel('Senha', { exact: true }).fill('Fixture password 74!');
    await page.getByLabel('Confirmar senha').fill('Fixture password 74!');
    await page.getByRole('button', { name: 'Criar conta' }).click();
    await page.getByLabel('Código de verificação').fill('123456');
    await page.getByRole('button', { name: 'Verificar email' }).click();
    await expect(page).toHaveURL('/inbox');
    await expect(page.getByRole('heading', { name: 'Caixa de entrada' })).toBeVisible();

    await expect
      .poll(() => conversions)
      .toMatchObject([
        {
          name: 'signup-completed',
          url: '/inbox?utm_source=community&utm_campaign=guide-index',
        },
      ]);
    await expect(page.locator('script[data-website-id]')).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole('heading', { name: 'Caixa de entrada' })).toBeVisible();
    expect(conversions).toHaveLength(1);

    await page.goto('/guides');
    await expect(
      page.getByRole('banner').getByRole('link', { name: 'Ver minhas vagas' }),
    ).toBeVisible();
  });

  test('an opted-out browser sends no analytics for a paid guide visit', async ({
    page,
    context,
  }) => {
    const tracked: string[] = [];
    await captureUmami(context, ({ name = 'view', url }) => {
      tracked.push(`${name} ${url}`);
    });
    await context.route('https://www.googletagmanager.com/gtag/js?**', (route) => {
      tracked.push('Google tag loaded');
      return route.abort();
    });
    await page.addInitScript(() => localStorage.setItem('umami.disabled', '1'));

    await page.goto(`${guidePaths['pt-BR']}?utm_source=google_ads_br&gclid=fixture-click`);
    await page.waitForLoadState('networkidle');
    expect(tracked).toEqual([]);
    expect(
      await page.evaluate(() =>
        Object.keys(localStorage).filter((key) => key.startsWith('rolewatch-guide:')),
      ),
    ).toEqual([]);
    expect((await context.cookies()).some(({ name }) => name === 'rolewatch-google-ad-click')).toBe(
      false,
    );
  });

  test('records one paid guide funnel through a preview in another tab', async ({
    page,
    context,
  }) => {
    await context.route(
      /^https:\/\/(?:challenges\.cloudflare\.com\/turnstile\/|fonts\.googleapis\.com\/)/,
      (route) => route.abort(),
    );
    const path = guidePaths['pt-BR'];
    const campaign =
      'utm_source=google_ads_br&utm_medium=cpc&utm_campaign=br_remote_search&utm_content=guide_ad&utm_term=vagas+remotas';
    const guide = `${path}?${campaign}`;
    const otherGuide = `${guidePaths.es}?${campaign}`;
    const tracked: string[] = [];
    const view = Promise.withResolvers<void>();
    await captureUmami(context, async ({ name = 'view', url, data }) => {
      tracked.push(data ? `${name} ${url} from ${data.guide}` : `${name} ${url}`);
      if (name === 'view' && url === guide) await view.promise;
    });

    await page.goto(`${guide}&unrelated=ignored`, { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('link', { name: /habilidades que você já tem/ })).toHaveAttribute(
      'href',
      `/guides/vagas-com-habilidades-transferiveis?${campaign}`,
    );
    const buttons = page.getByRole('link', { name: 'Buscar vagas com o Rolewatch' });
    await expect(buttons).toHaveCount(2);
    await expect(buttons.first()).toBeInViewport();
    const [signup] = await Promise.all([
      context.waitForEvent('page'),
      page.getByRole('link', { name: 'Teste a busca do Rolewatch' }).click({ button: 'middle' }),
    ]);
    try {
      await expect(signup).toHaveURL(/\/preview\?utm_source=google_ads_br.+signup_entry=/);
      await expect(signup.locator('html')).toHaveAttribute('lang', 'pt-BR');
      await expect(signup.locator('link[rel="canonical"]')).toHaveAttribute(
        'href',
        'https://rolewatch.app/preview',
      );
      await expect.poll(() => tracked).toEqual([`view ${guide}`]);
    } finally {
      view.resolve();
    }
    const previewOpen = `guide-preview-opened ${guide} from ${path}`;
    await expect.poll(() => tracked).toEqual([`view ${guide}`, previewOpen]);
    await signup.reload({ waitUntil: 'domcontentloaded' });
    await signup.getByRole('banner').getByRole('link', { name: 'Criar conta' }).click();
    const guideClick = `guide-signup-clicked ${guide} from ${path}`;
    await expect.poll(() => tracked).toEqual([`view ${guide}`, previewOpen, guideClick]);

    await page.getByLabel('Idioma', { exact: true }).click();
    await page.getByRole('link', { name: 'Español', exact: true }).click();
    await expect(page).toHaveURL(otherGuide);
    await expect
      .poll(() => tracked)
      .toEqual([`view ${guide}`, previewOpen, guideClick, `view ${otherGuide}`]);
    await page.getByRole('banner').getByRole('link', { name: 'Crear cuenta' }).click();
    const translationClick = `guide-signup-clicked ${otherGuide} from ${guidePaths.es}`;
    await expect.poll(() => tracked.at(-1)).toBe(translationClick);
    await signup.getByLabel('Idioma', { exact: true }).click();
    await signup.getByRole('button', { name: 'English', exact: true }).click();
    await signup.getByRole('main').getByRole('link', { name: 'Sign in', exact: true }).click();
    await expect(signup.getByRole('heading', { name: 'Sign in to Rolewatch' })).toBeVisible();
    await signup.getByRole('main').getByRole('link', { name: 'Sign up', exact: true }).click();
    await fillSignupDetails(signup, `guide-signup-${Date.now()}@example.test`);
    await submitSignupPasswords(signup);
    await signup.getByLabel('Verification code').fill('123456');
    await signup.getByRole('button', { name: 'Verify email' }).click();
    await expect(signup).toHaveURL('/inbox');
    await expect
      .poll(() => tracked)
      .toEqual([
        `view ${guide}`,
        previewOpen,
        guideClick,
        `view ${otherGuide}`,
        translationClick,
        `signup-completed /inbox?${campaign} from ${path}`,
      ]);
  });

  test('?analytics=off sets the flag before Umami loads and ?analytics=on clears it', async ({
    page,
    context,
  }) => {
    // Stub the tracker so it records the flag at the moment it executes.
    await context.route('https://cloud.umami.is/script.js', (route) =>
      route.fulfill({
        contentType: 'text/javascript',
        body: "window.flagAtUmamiLoad = localStorage.getItem('umami.disabled');",
      }),
    );

    await page.goto('/?analytics=off');
    await expect.poll(() => page.evaluate(() => Reflect.get(window, 'flagAtUmamiLoad'))).toBe('1');

    await expect(page).toHaveURL('/');
    await expect(page.getByRole('status')).toHaveText('Analytics off for this browser.');

    await page.goto('/?analytics=on');
    await expect.poll(() => page.evaluate(() => localStorage.getItem('umami.disabled'))).toBeNull();
    await expect(page.getByRole('status')).toHaveText('Analytics on for this browser.');
  });
});

test('an invited email user corrects a rejected password and verifies before signing in', async ({
  page,
}) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'signup@example.test');
  await submitSignupPasswords(page, 'weak');
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'Choose a stronger password and try again.',
  );
  await submitSignupPasswords(page);
  await expect(page.getByRole('heading', { name: 'Verify your email' })).toBeVisible();
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  await page.reload();
  await expect(page.getByText('signup@example.test')).toBeVisible();
  await page.getByLabel('Verification code').fill('000000');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'That code is incorrect or expired.',
  );
  await page.getByLabel('Verification code').fill('123456');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page).toHaveURL('/inbox');
  await expect(page.getByRole('heading', { name: 'Job inbox' })).toBeVisible();
});

test('a denied signup can request an invite while signed out', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'uninvited@example.test');
  await submitSignupPasswords(page);
  await page.getByLabel('Verification code').fill('123456');
  await page.getByRole('button', { name: 'Verify email' }).click();
  await expect(page.getByRole('main').getByRole('alert')).toContainText('Rolewatch invitation');
  expect((await page.context().cookies()).some((cookie) => cookie.name === 'wos-session')).toBe(
    false,
  );
  expect((await page.request.get('/inbox', { maxRedirects: 0 })).status()).toBe(307);
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await expect(page.getByRole('heading', { name: 'Request a beta invite' })).toBeVisible();
});

test('email verification handles the WorkOS resend limit', async ({ page }) => {
  await page.goto('/auth/start?mode=sign-up');
  await fillSignupDetails(page, 'resend@example.test');
  await submitSignupPasswords(page);
  const resend = page.getByRole('button', { name: 'Send a new code' });
  await resend.click();
  await expect(page.getByRole('status')).toHaveText('We sent a new code.');
  await resend.click();
  await expect(page.getByRole('main').getByRole('alert')).toHaveText(
    'Too many codes requested. Try again shortly.',
  );
});

test('the auth start route rejects other providers', async ({ request }) => {
  const response = await request.get('/auth/start?provider=GitHubOAuth', { maxRedirects: 0 });
  expect(response.status()).toBe(404);
});

test('filters Admin workspaces by status', async ({ page }) => {
  await signIn(page);
  await page.goto('/admin');
  const seats = page.getByText('Workspaces', { exact: true }).locator('..').getByRole('definition');
  await expect(seats).toHaveText('1');
  const status = page.getByRole('combobox', { name: 'Status', exact: true });
  await chooseOption(status, 'Blocked');
  await expect(page.getByText('No workspaces match.')).toBeVisible();
  await chooseOption(status, 'All');
  await expect(
    page.getByRole('table', { name: 'Workspace activity and provider usage' }),
  ).toBeVisible();
});

test('Pilot Admin blocks and unblocks another workspace, never its own', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const other = {
    id: 'other',
    auth_subject: 'user_other',
    email: 'other@example.test',
    invite_source: null,
    joined_at: null,
    last_activity_at: null,
    blocked_at: null as string | null,
    is_self: false,
    last_admin_action: null,
    matches: 0,
    applications: 0,
    opened_posts: 0,
    skipped: 0,
    openai_calls: 0,
    openai_estimated_dollars: null,
    exa_calls: 0,
    exa_estimated_dollars: null,
  };
  const patches: unknown[] = [];
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.workspaces.push(other);
    overview.workspace_limit = 2;
    overview.occupied_seats = other.blocked_at ? 1 : 2;
    overview.invitations.push({
      email: 'pending@example.test',
      approved_at: null,
      email_sent_at: null,
    });
    await route.fulfill({ response, json: overview });
  });
  await page.route('**/api/admin/workspaces/other', async (route) => {
    const body = route.request().postDataJSON();
    patches.push(body);
    other.blocked_at = body.blocked ? '2026-12-10T12:00:00Z' : null;
    await route.fulfill({ json: { blocked: body.blocked } });
  });
  await signIn(page);
  await page.goto('/admin');

  const usage = page.getByRole('table', { name: 'Workspace activity and provider usage' });
  await expect(usage.getByRole('columnheader', { name: 'Matches', exact: true })).toBeVisible();
  await expect(usage.getByRole('columnheader', { name: 'Searches', exact: true })).toHaveCount(0);

  const seats = page.getByText('Workspaces', { exact: true }).locator('..').getByRole('definition');
  const sendEmail = page.getByRole('button', { name: 'Send email to pending@example.test' });
  const warning = page.getByText('You can send more invitations when a workspace slot opens.');
  await page.getByRole('button', { name: 'pilot@example.test' }).click();
  await expect(page.getByRole('button', { name: 'Block workspace' })).toHaveCount(0);

  await page.getByRole('button', { name: 'other@example.test' }).click();
  const open = page.getByRole('button', { name: 'Block workspace' });
  await open.click();
  const dialog = page.getByRole('dialog', { name: 'Block workspace?' });
  const submit = dialog.getByRole('button', { name: 'Block workspace' });
  await expect(submit).toBeDisabled();
  await dialog.getByRole('textbox', { name: 'Reason' }).fill('Abuse report');
  await submit.click();
  await expect(dialog).toBeHidden();
  expect(patches).toEqual([{ blocked: true, reason: 'Abuse report' }]);

  await expect(seats).toHaveText('1 of 2');
  await expect(sendEmail).toBeVisible();
  await expect(warning).toHaveCount(0);

  await page.getByRole('button', { name: 'Unblock workspace' }).click();
  const undo = page.getByRole('dialog', { name: 'Unblock workspace?' });
  await undo.getByRole('textbox', { name: 'Reason' }).fill('Resolved');
  await undo.getByRole('button', { name: 'Unblock workspace' }).click();
  await expect(undo).toBeHidden();
  expect(patches.at(-1)).toEqual({ blocked: false, reason: 'Resolved' });
  await expect(seats).toHaveText('2 of 2');
  await expect(warning).toBeVisible();
  await expect(sendEmail).toHaveCount(0);
});

test('Pilot Admin explains why an invitation was not saved', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const outcomes = [
    [
      'blocked',
      'blocked@example.test',
      '{name} has a blocked workspace. Unblock it to restore access.',
    ],
    ['already_joined', 'joined@example.test', '{name} already has access.'],
    ['already_used', 'used@example.test', '{name} has an invitation that was already used.'],
  ] as const;
  let next = 0;
  await page.route('**/api/admin/invitations/approve', async (route) => {
    const [status, email] = outcomes[next++];
    await route.fulfill({ json: { status, email, workspace_id: 'pilot-workspace' } });
  });
  await signIn(page);
  await page.goto('/admin');
  for (const [, email, message] of outcomes) {
    await page.getByRole('button', { name: 'Invite user' }).click();
    const dialog = page.getByRole('dialog', { name: 'Invite user' });
    await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
    await dialog.getByRole('button', { name: 'Approve and email' }).click();
    await expect(dialog).toContainText(message.replace('{name}', email));
    if (email.startsWith('blocked')) {
      await dialog.getByRole('button', { name: 'View workspace' }).click();
      await expect(dialog).toBeHidden();
    } else {
      await dialog.getByRole('button', { name: 'Done' }).click();
    }
  }
});

test('Admin shows index crawls and cancels a stuck matching pass', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const pass = {
    id: 'pass-1',
    workspace_id: 'other',
    email: 'other@example.test',
    kind: 'search',
    state: 'screening',
    error: null,
    created_at: '2026-12-11T05:10:00Z',
    finished_at: null,
    total: 40,
    checked: 12,
    matches: 3,
    waiting: 28,
    resumes_at: '2026-12-12T00:00:00Z',
    wait_reasons: ['shared_inference'],
    issues: [],
  };
  let cancelled = 0;
  await page.route('**/api/admin/crawls', (route) =>
    route.fulfill({
      json: {
        index: { active_sources: 3, paused_sources: 1, open_openings: 1200, new_on_last_crawl: 40 },
        crawls: [
          {
            id: 7,
            scope: 'workday',
            state: 'running',
            slot: '2026-12-11T05:00:00Z',
            started_at: '2026-12-11T05:00:00Z',
            finished_at: null,
            subset: false,
            sources: 300,
            failed_sources: null,
            left_unread: 120,
            read: 180,
            failed: 2,
            seen: 9000,
            new_openings: 40,
            closed: 12,
            failures: [{ error: 'MovingListing', sources: 2 }],
          },
        ],
      },
    }),
  );
  await page.route('**/api/admin/match-passes', (route) =>
    route.fulfill({ json: { match_runs: [pass] } }),
  );
  await page.route('**/api/admin/workspaces/other/runs/pass-1/cancel', (route) => {
    cancelled++;
    Object.assign(pass, { state: 'cancelled', waiting: 0, resumes_at: null });
    return route.fulfill({ json: { cancelled: true } });
  });
  await signIn(page);
  await page.goto('/admin');
  await expect(page.getByRole('table', { name: 'Index crawls' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Index crawls', exact: true }).click();
  await expect(page).toHaveURL('/admin/crawls');
  await expect(page.getByRole('definition').filter({ hasText: '1,200' })).toBeVisible();
  const crawls = page.getByRole('table', { name: 'Index crawls' });
  await expect(crawls.getByRole('rowheader', { name: 'Workday' })).toBeVisible();
  await expect(crawls.getByText('120 left unread')).toBeVisible();
  await crawls.getByRole('button', { name: 'Details' }).click();
  await expect(crawls.getByText('2 sources: MovingListing')).toBeVisible();
  await page.getByRole('link', { name: 'Matching passes', exact: true }).click();
  const passes = page.getByRole('table', { name: 'Matching passes' });
  await expect(passes.getByText('12 of 40')).toBeVisible();
  await passes.getByRole('button', { name: 'Details' }).click();
  await passes.getByRole('button', { name: 'Cancel pass' }).click();
  await expect.poll(() => cancelled).toBe(1);
  await expect(passes.getByText('Cancelled', { exact: true })).toBeVisible();
});

test('an invitation saved without a seat count stays visible after refresh', async ({ page }) => {
  await signIn(page);
  const workspaces = '**/api/admin/workspaces';
  let overviewReads = 0;
  await page.route(workspaces, async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    delete overview.occupied_seats;
    overview.workspace_limit = 2;
    overview.spend.today = ++overviewReads;
    overview.workspaces.push({
      ...overview.workspaces[0],
      id: 'first',
      auth_subject: 'user_first',
      email: 'aaa@example.test',
      is_self: false,
      openai_calls: 0,
      openai_estimated_dollars: null,
      exa_calls: 0,
      exa_estimated_dollars: null,
    });
    await route.fulfill({ response, json: overview });
  });
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await page.getByRole('link', { name: 'Admin', exact: true }).click();
  await expect(page).toHaveURL('/admin');
  await expect(page.getByRole('heading', { level: 1, name: 'Admin', exact: true })).toBeVisible();
  const usage = page.getByRole('table', { name: 'Workspace activity and provider usage' });
  await test.step('shows job counts and fits a saved admin note', async () => {
    const account = usage.getByRole('row', { name: /pilot@example\.test/ });
    for (const [label, count] of [
      ['Post opened', '17'],
      ['Applied', '7'],
      ['Skipped', '4'],
    ]) {
      await expect(account.locator(`td[data-label="${label}"]`)).toHaveText(count);
    }
    await expect(account.getByText('Active', { exact: true })).toHaveCount(0);
    await account.getByRole('button', { name: 'pilot@example.test' }).click();
    const note = usage.locator('dd').filter({ hasText: 'https://support.example.test/case/' });
    const overflow = await note.evaluate((element) => {
      const range = document.createRange();
      range.selectNode(element.firstChild!);
      return (
        range.getBoundingClientRect().right -
        element.closest('.pilot-admin-table')!.getBoundingClientRect().right
      );
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
  // The phone layout hides the column headers, so sort through the picker that shares their state.
  const accountOrder = () => usage.locator('tbody tr button.pilot-admin-account').allInnerTexts();
  await chooseOption(page.getByRole('combobox', { name: 'Sort by', exact: true }), 'Account');
  expect(await accountOrder()).toEqual(['aaa@example.test', 'pilot@example.test']);
  await page.getByRole('button', { name: 'Ascending' }).click();
  expect(await accountOrder()).toEqual(['pilot@example.test', 'aaa@example.test']);
  await expect(
    usage.getByRole('cell', { name: '127 calls $0.70 estimated', exact: true }),
  ).toBeVisible();
  await expect(
    usage.getByRole('cell', { name: '73 calls $1,234.56 estimated', exact: true }),
  ).toBeVisible();
  await expect(page.getByText('Workspaces', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  const email = `invite-${Date.now()}@example.test`;
  await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
  const refresh = page.waitForResponse((response) =>
    response.url().endsWith('/api/admin/workspaces'),
  );
  await dialog.getByRole('button', { name: 'Create invitation' }).click();
  const overview = await (await refresh).json();
  await expect(page.getByText('AI spend today', { exact: true }).locator('..')).toContainText(
    `$${overview.spend.today}.00`,
  );
  await expect(dialog).toBeHidden();
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const invitation = pending.getByRole('listitem').filter({ hasText: email });
  const sendEmail = invitation.getByRole('button', { name: `Send email to ${email}` });
  await expect(invitation).toContainText('Email not sent');
  await expect(sendEmail).toHaveCount(0);
  await expect(
    pending.getByText('You can send more invitations when a workspace slot opens.'),
  ).toHaveCount(0);
  await expect(pending.and(page.locator('.pilot-admin-table ~ section'))).toBeVisible();

  await page.unroute(workspaces);
  await page.reload();
  await expect(sendEmail).toBeVisible();

  await test.step('fits the Exa column in Spanish at a narrow desktop width', async () => {
    await page.setViewportSize({ width: 1096, height: 880 });
    await page.context().addCookies([{ name: 'rolewatch-locale', value: 'es', url: page.url() }]);
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('lang', 'es');
    const frame = page.locator('.pilot-admin-table');
    await expect(frame.locator('td[data-label="Exa"]').first()).toBeVisible();
    await expect
      .poll(() => frame.evaluate((element) => element.scrollWidth - element.clientWidth))
      .toBe(0);
  });
});

async function submitInviteRequest(page: Page, email: string) {
  await page.getByRole('textbox', { name: 'Email address' }).fill(email);
  await page.getByRole('button', { name: 'Submit request' }).click();
  await expect(page.getByRole('status')).toContainText('Request received.');
}

test('landing analytics records the invite click and the successful request separately', async ({
  page,
}) => {
  const events = await landingEvents(page);

  await page.goto('/?utm_source=community');
  await page.getByRole('link', { name: 'Request an invite' }).first().click();
  await expect(page.getByRole('heading', { name: 'Request a beta invite' })).toBeVisible();
  expect(await events()).toEqual(['invite-cta-clicked']);

  await submitInviteRequest(page, `analytics-${Date.now()}@example.test`);
  await expect.poll(events).toEqual(['invite-cta-clicked', 'invite-request-submitted']);
});

test('a visitor’s request can be approved and emailed from Pilot Admin', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const email = `request-${Date.now()}@example.test`;
  const source = '?utm_source=community';
  await page.goto(`/${source}`);
  await expect(page.getByRole('link', { name: 'Guides', exact: true })).toHaveCount(1);
  await page
    .getByRole('navigation', { name: 'Footer' })
    .getByRole('link', { name: 'Guides', exact: true })
    .click();
  const english = page.locator(`h2 a[href="${guidePaths.en}${source}"]`);
  const topic = page.getByRole('region').filter({ has: english });
  await expect(topic.locator('a[hreflang]:not([hreflang="en"])')).toHaveCount(0);
  await english.click();
  const examples = page.locator('table[aria-labelledby="location-examples"]');
  await expect(examples.getByRole('rowheader').first()).toBeVisible();
  await page.getByLabel('Language', { exact: true }).click();
  await page.getByRole('link', { name: 'Español', exact: true }).click();
  await expect(page).toHaveURL(`${guidePaths.es}${source}`);
  await page.getByLabel('Idioma', { exact: true }).click();
  await page.getByRole('link', { name: 'Português', exact: true }).click();
  await expect(page).toHaveURL(`${guidePaths['pt-BR']}${source}`);
  await expect(page.getByRole('link', { name: 'Todos os guias' })).toHaveAttribute(
    'href',
    `/guides${source}`,
  );
  await page.locator(`article a[href="/pt-br${source}"]`).first().click();
  await expect(page.getByRole('link', { name: 'Pedir um convite' }).first()).toHaveAttribute(
    'href',
    '/sign-in?request=invite&utm_source=community',
  );
  await page.getByRole('link', { name: 'Entrar', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Entrar no Rolewatch' })).toBeVisible();
  await page.getByLabel('Idioma', { exact: true }).click();
  await page.getByRole('button', { name: 'English', exact: true }).click();
  await page.getByRole('link', { name: 'Request an invite' }).click();
  await submitInviteRequest(page, email);
  await signIn(page);
  const direct = await page.request.post('/api/invite-requests', {
    headers: { Origin: baseURL! },
    data: { email },
  });
  expect(direct.status()).toBe(404);
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const visitor = requests.getByRole('listitem').filter({ hasText: email });
  await expect(visitor).toContainText('Source: community');
  const approve = visitor.getByRole('button', { name: `Invite ${email}` });
  await approve.click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await expect(dialog.getByRole('textbox', { name: 'Email address' })).toHaveValue(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();
  await expect(approve).toHaveCount(0);
  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const pendingInvite = pending.getByRole('listitem').filter({ hasText: email });
  await expect(pendingInvite).toContainText('Email sent');
  await expect(pendingInvite).toContainText('Source: community');
  await expect(pending.getByRole('button', { name: 'Copy invite link' })).toHaveCount(0);
});

async function holdAdminAction(page: Page, path: string) {
  const { promise: pending, resolve: release } = Promise.withResolvers<void>();
  await page.route(`**/api/admin/${path}`, async (route) => {
    await pending;
    await route.continue();
  });
  return release;
}

test('Pilot Admin can decline requests independently and restore focus after the last one', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 430 });
  const stamp = Date.now();
  const email = `decline-${stamp}@example.test`;
  const otherEmail = `other-${stamp}@example.test`;
  await page.goto('/sign-in?request=invite');
  await submitInviteRequest(page, email);
  await page.reload();
  await submitInviteRequest(page, otherEmail);

  await signIn(page);
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.invite_requests = overview.invite_requests.filter((request: { email: string }) =>
      [email, otherEmail].includes(request.email),
    );
    await route.fulfill({ response, json: overview });
  });
  await page.goto('/admin');
  const requests = page.getByRole('region', { name: 'Invite requests' });
  const decline = requests.getByRole('button', { name: `Decline ${email}` });
  const otherDecline = requests.getByRole('button', { name: `Decline ${otherEmail}` });
  const release = await holdAdminAction(page, 'invite-requests/decline');
  try {
    await decline.click();
    await expect(decline).toBeDisabled();
    await expect(otherDecline).toBeEnabled();
    await expect(otherDecline).toHaveText('Decline');
  } finally {
    release();
  }
  await expect(requests.getByText(email, { exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.reload();
  await expect(otherDecline).toBeVisible();
  await expect(requests.getByText(email, { exact: true })).toHaveCount(0);

  const inviteUser = page.getByRole('button', { name: 'Invite user', exact: true });
  await otherDecline.focus();
  await otherDecline.evaluate((button) => button.scrollIntoView({ block: 'center' }));
  await expect(inviteUser).not.toBeInViewport();

  await otherDecline.press('Enter');
  await expect(requests).toHaveCount(0);
  await expect(page.getByRole('status').filter({ hasText: 'Request declined.' })).toBeVisible();
  await expect(inviteUser).toBeFocused();
  await expect(inviteUser).toBeInViewport({ ratio: 1 });
});

test('Pilot Admin can retry, resend, and cancel a pending invitation', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await signIn(page);
  await page.goto('/admin');
  const email = `retry-${Date.now()}@example.test`;
  const otherEmail = 'someone-with-a-much-longer-address@example.test';
  await page.getByRole('button', { name: 'Invite user' }).click();
  const dialog = page.getByRole('dialog', { name: 'Invite user' });
  await dialog.getByRole('textbox', { name: 'Email address' }).fill(email);
  await dialog.getByRole('button', { name: 'Approve and email' }).click();

  const pending = page.getByRole('region', { name: 'Pending invitations' });
  const earlier = pending.getByRole('listitem').filter({ hasText: email });
  await expect(pending.getByRole('alert')).toContainText(email);
  await expect(earlier).toContainText('Email not sent');
  await page.route('**/api/admin/workspaces', async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.invitations.push({ email: otherEmail, approved_at: null, email_sent_at: null });
    await route.fulfill({ response, json: overview });
  });
  await page.reload();
  const sendEmail = earlier.getByRole('button', { name: `Send email to ${email}` });
  const cancel = earlier.getByRole('button', { name: `Cancel invite for ${email}` });
  const otherSend = pending.getByRole('button', { name: `Send email to ${otherEmail}` });
  await expect(otherSend).toBeVisible();
  const release = await holdAdminAction(page, 'invitations/email');
  try {
    await sendEmail.click();
    await expect(sendEmail).toBeDisabled();
    await expect(sendEmail).toHaveText('Sending…');
    await expect(cancel).toBeDisabled();
    await expect(cancel).toHaveCSS('opacity', '1');
    await expect(otherSend).toBeEnabled();
    await expect(otherSend).toHaveText('Send email');
    const sendBox = await sendEmail.boundingBox();
    const otherBox = await otherSend.boundingBox();
    if (!sendBox || !otherBox) throw new Error('Both invitation actions must be visible');
    expect(sendBox.x + sendBox.width).toBeCloseTo(otherBox.x + otherBox.width, 0);
  } finally {
    release();
  }
  await expect(earlier).toContainText('Email sent');
  await earlier.getByRole('button', { name: `Resend email to ${email}` }).click();
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation resent to ${email}.` }),
  ).toBeVisible();
  page.once('dialog', (confirmation) => confirmation.dismiss());
  await cancel.click();
  await expect(earlier).toContainText('Email sent');
  page.once('dialog', (confirmation) => confirmation.accept());
  await cancel.click();
  await expect(earlier).toHaveCount(0);
  await expect(
    pending.getByRole('status').filter({ hasText: `Invitation canceled for ${email}.` }),
  ).toBeVisible();
});

test('Railway returns 503 when WorkOS is disabled', async ({ request }) => {
  test.skip(!unconfiguredOrigin, 'Requires the unconfigured Railway fixture');

  await expect(async () => {
    for (const path of ['/', '/privacy', '/contact', '/api/health']) {
      const response = await request.get(unconfiguredOrigin + path, { maxRedirects: 0 });
      expect(response.status()).toBe(503);
      expect(response.headers()['cache-control']).toContain('no-store');
    }
  }).toPass({ timeout: 10_000 });
});
