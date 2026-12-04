import { createHash, generateKeyPairSync, sign } from 'node:crypto';
import { createServer } from 'node:http';
import { json } from 'node:stream/consumers';

const user = {
  id: 'user_fixture',
  email: 'pilot@example.test',
  email_verified: true,
  first_name: 'Pilot',
  last_name: 'Tester',
};
const workspace = {
  id: 'pilot-workspace',
  auth_subject: user.id,
  email: user.email,
  joined_at: null,
  last_activity_at: null,
  blocked_at: null,
  is_self: true,
  last_admin_action: null,
  first_search: null,
  latest_search: null,
  applications: 0,
  openai_calls: 0,
  input_tokens: 0,
  output_tokens: 0,
  exa_calls: 0,
  exa_estimated_dollars: null,
};
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'browser-test', alg: 'RS256' };
const encode = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
const now = Math.floor(Date.now() / 1000);
const payload = encode({
  iss: process.env.WORKOS_ISSUER,
  client_id: process.env.WORKOS_CLIENT_ID,
  sub: user.id,
  email: user.email,
  email_verified: true,
  sid: 'session_fixture',
  iat: now,
  auth_time: now,
  exp: now + 3600,
});
const unsigned = `${encode({ alg: jwk.alg, kid: jwk.kid })}.${payload}`;
const token = `${unsigned}.${sign('sha256', Buffer.from(unsigned), privateKey).toString('base64url')}`;
const invitations = new Map();
const requests = new Map();

createServer(async (request, response) => {
  response.setHeader('Content-Type', 'application/json');
  const url = new URL(request.url, 'http://localhost');
  if (request.method === 'GET' && url.pathname === '/user_management/authorize') {
    const params = url.searchParams;
    const callback = new URL(process.env.ROLEWATCH_AUTH_CALLBACK_URL);
    if (
      params.get('redirect_uri') !== callback.href ||
      params.get('code_challenge_method') !== 'S256'
    ) {
      return response.writeHead(400).end('{}');
    }
    const google = params.get('provider') === 'GoogleOAuth';
    const checkEmail = google && request.headers['x-fixture-verify-email'];
    callback.searchParams.set('state', params.get('state'));
    callback.searchParams.set(
      'code',
      `${checkEmail ? 'verification-required' : 'success'}.${params.get('code_challenge')}`,
    );
    if (google && request.headers['x-fixture-google-chooser']) {
      return response
        .writeHead(200, {
          'Content-Type': 'text/html',
          'Cross-Origin-Opener-Policy': 'same-origin',
          'Cache-Control': 'no-store',
        })
        .end(`<a href="${callback.href.replaceAll('&', '&amp;')}">Use pilot account</a>`);
    }
    return response.writeHead(302, { location: callback.href, 'Cache-Control': 'no-store' }).end();
  }
  if (request.url === `/sso/jwks/${process.env.WORKOS_CLIENT_ID}`) {
    return response.end(JSON.stringify({ keys: [jwk] }));
  }
  if (request.method === 'POST' && request.url === '/user_management/authenticate') {
    try {
      const { code, code_verifier } = await json(request);
      const [result, challenge] = code.split('.');
      if (challenge !== createHash('sha256').update(code_verifier).digest('base64url')) {
        throw new Error('Invalid fixture code verifier');
      }
      if (result === 'verification-required') {
        return response.writeHead(400).end(
          JSON.stringify({
            code: 'email_verification_required',
            pending_authentication_token: 'fixture-pending-authentication-token',
          }),
        );
      }
      if (result !== 'success') throw new Error('Invalid fixture code');
      response.end(
        JSON.stringify({ user, access_token: token, refresh_token: 'fixture-refresh-token' }),
      );
    } catch {
      response.writeHead(400).end('{}');
    }
    return;
  }
  if (request.method === 'POST' && request.url === '/internal/invite-requests') {
    const { email } = await json(request);
    requests.set(email, { email, requested_at: new Date().toISOString() });
    return response.writeHead(201).end(JSON.stringify({ ok: true }));
  }
  if (request.headers.authorization === `Bearer ${token}`) {
    if (
      request.method === 'GET' &&
      (request.url === '/api/session' || request.url === '/api/session/access')
    ) {
      return response.end(JSON.stringify({ is_admin: true }));
    }
    if (request.method === 'GET' && request.url === '/api/admin/workspaces') {
      return response.end(
        JSON.stringify({
          workspaces: [workspace],
          workspace_limit: null,
          invitations: [...invitations].map(([email, state]) => ({ email, ...state })),
          invite_requests: [...requests.values()].filter(({ email }) => !invitations.has(email)),
          providers: { openai: { calls: 0, limit: null }, exa: { calls: 0, limit: null } },
        }),
      );
    }
    if (request.method === 'POST' && request.url === '/api/admin/invitations/approve') {
      const { email, send_email } = await json(request);
      const saved = invitations.get(email) ?? {
        approved_at: new Date().toISOString(),
        email_sent_at: null,
      };
      if (send_email && !email.startsWith('retry-'))
        saved.email_sent_at ??= new Date().toISOString();
      invitations.set(email, saved);
      return response.end(
        JSON.stringify({
          email,
          status: 'ready',
          email_sent: send_email ? Boolean(saved.email_sent_at) : undefined,
        }),
      );
    }
    if (request.method === 'POST' && request.url === '/api/admin/invitations/email') {
      const { email, approved_at, resend_if_sent_at } = await json(request);
      const saved = invitations.get(email);
      if (saved?.approved_at !== approved_at) return response.writeHead(404).end('{}');
      if (saved.email_sent_at === (resend_if_sent_at ?? null)) {
        saved.email_sent_at = new Date().toISOString();
      }
      return response.end(JSON.stringify({ email, status: 'ready', email_sent: true }));
    }
    if (request.method === 'POST' && request.url === '/api/admin/invitations/cancel') {
      const { email, approved_at } = await json(request);
      if (invitations.get(email)?.approved_at !== approved_at)
        return response.writeHead(404).end('{}');
      invitations.delete(email);
      return response.end(JSON.stringify({ canceled: true }));
    }
    if (request.method === 'POST' && request.url === '/api/admin/invite-requests/decline') {
      const { email } = await json(request);
      requests.delete(email);
      return response.end(JSON.stringify({ declined: true }));
    }
  }
  response.writeHead(404).end('{}');
}).listen(
  Number(process.env.WORKOS_API_PORT),
  process.env.ROLEWATCH_TEST_WORKOS_HOST ?? '127.0.0.1',
);
