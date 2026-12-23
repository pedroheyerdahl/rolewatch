import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import {
  captureUmami,
  fillSignupDetails,
  guidePaths,
  landingEvents,
  submitSignupPasswords,
} from './pilot';

test.skip(({ baseURL }) => !baseURL, 'Requires the WorkOS pilot fixture');

test.describe('open signup', () => {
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

  test('the preview resumes at pay after reloading during matching or at the daily limit', async ({
    page,
  }) => {
    await page.clock.setFixedTime(new Date('2026-12-16T23:58:00Z'));
    let interrupted = false;
    let full = true;
    await page.route('**/preview/matches', (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      // Leave the first request pending so reload interrupts it.
      if (!interrupted) {
        interrupted = true;
        return;
      }
      return route.fulfill({ json: full ? { full: true } : { matches: [] } });
    });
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
    const matchRequest = page.waitForRequest(
      (request) => request.url().endsWith('/preview/matches') && request.method() === 'POST',
    );
    await show.click();
    const { revision } = (await matchRequest).postDataJSON();
    expect(revision).toMatch(/\S/);
    const signup = page.getByRole('banner').getByRole('link', { name: 'Sign up' });
    await page.reload();
    await expect(show).toBeVisible();
    await expect
      .poll(async () =>
        new URL((await signup.getAttribute('href'))!, page.url()).searchParams.get(
          'preview_revision',
        ),
      )
      .toBe(revision);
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
