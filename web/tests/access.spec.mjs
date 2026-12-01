import { expect, test } from '@playwright/test';

const origin = process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3139';
const password = process.env.ROLEWATCH_TEST_WEB_PASSWORD;

function basic(value) {
  return `Basic ${Buffer.from(`rolewatch:${value}`).toString('base64')}`;
}

test('the web app and API require the deployment password', async ({ request }) => {
  test.skip(!password, 'Requires a test deployment with authentication enabled');

  for (const path of ['/', '/api/health']) {
    const anonymous = await request.get(origin + path);
    expect(anonymous.status()).toBe(401);
    expect(anonymous.headers()['www-authenticate']).toContain('Basic');
    expect(anonymous.headers()['cache-control']).toContain('no-store');

    const unauthenticated = await request.get(origin + path, {
      headers: { Authorization: basic('incorrect') },
    });
    expect(unauthenticated.status()).toBe(401);

    const authenticated = await request.get(origin + path, {
      headers: { Authorization: basic(password) },
    });
    expect(authenticated.ok()).toBe(true);
  }

  const crossOrigin = await request.put(origin + '/api/health', {
    headers: { Authorization: basic(password), Origin: 'https://example.com' },
  });
  expect(crossOrigin.status()).toBe(403);

  const sameOrigin = await request.put(origin + '/api/health', {
    headers: { Authorization: basic(password), Origin: origin },
  });
  expect(sameOrigin.status()).toBe(405);
});
