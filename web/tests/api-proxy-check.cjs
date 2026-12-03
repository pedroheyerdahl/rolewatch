require('next/dist/server/node-environment-baseline');
const assert = require('node:assert/strict');
const { test } = require('node:test');
const { NextRequest } = require('next/server');
const { routeModule } = require('../.next/server/app/api/[...path]/route.js');

test('rejects a declared oversized résumé before reading its body', async ({ mock }) => {
  mock.method(globalThis, 'fetch', () => {
    throw new Error('Unexpected upstream request');
  });
  const path = ['profile', 'resume', 'preview'];
  const request = new NextRequest(`http://localhost/api/${path.join('/')}`, {
    method: 'POST',
    headers: { 'content-length': String(5 * 1024 * 1024 + 1), 'content-type': 'text/plain' },
    body: 'Résumé text',
  });

  const response = await routeModule.userland.POST(request, { params: Promise.resolve({ path }) });

  assert.equal(request.bodyUsed, false);
  assert.equal(response.status, 413);
});
