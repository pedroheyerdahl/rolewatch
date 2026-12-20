import { expect, type BrowserContext, type Page } from '@playwright/test';

export const guidePaths = {
  en: '/guides/remote-jobs-from-your-country',
  'pt-BR': '/guides/remote-jobs-from-brazil',
  es: '/guides/empleos-remotos-internacionales',
};

export async function signIn(page: Page) {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in', exact: true }).click();
  await page.getByRole('link', { name: 'Continue with Google' }).click();
  await page.getByRole('button', { name: 'Continue as Pilot Tester' }).click();
  await expect(page).toHaveURL('/inbox');
}

export async function fillSignupDetails(page: Page, email: string) {
  await page.getByLabel('First name').fill('Pilot');
  await page.getByLabel('Last name').fill('Tester');
  await page.getByLabel('Email address').fill(email);
}

export async function submitSignupPasswords(
  page: Page,
  password = 'Fixture password 74!',
  confirmation = password,
) {
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByLabel('Confirm password').fill(confirmation);
  await page.getByRole('button', { name: 'Create account' }).click();
}

export async function landingEvents(page: Page) {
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

export async function captureUmami(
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

export async function submitInviteRequest(page: Page, email: string) {
  await page.getByRole('textbox', { name: 'Email address' }).fill(email);
  await page.getByRole('button', { name: 'Submit request' }).click();
  await expect(page.getByRole('status')).toContainText('Request received.');
}

export async function holdAdminAction(page: Page, path: string) {
  const { promise: pending, resolve: release } = Promise.withResolvers<void>();
  await page.route(`**/api/admin/${path}`, async (route) => {
    await pending;
    await route.continue();
  });
  return release;
}
