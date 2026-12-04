import { createHash, generateKeyPairSync, randomUUID, sign } from 'node:crypto';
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
const sessions = new Map();
const workspaceOwners = new Set([user.id]);
const invitations = new Map();
const requests = new Map();
const accounts = new Map();
const pendingVerifications = new Map();
const fixturePassword = 'Fixture password 74!';

function sendJson(response, body, status = 200) {
  return response.writeHead(status).end(JSON.stringify(body));
}

function createAccount(email, first_name = 'Pilot', last_name = 'Tester', email_verified = false) {
  const account = {
    user: { id: `user_${email.split('@')[0]}`, email, first_name, last_name, email_verified },
    resendRequests: 0,
  };
  accounts.set(email, account);
  return account;
}

function authenticate(response, account, authentication_method) {
  const payload = encode({
    iss: process.env.WORKOS_ISSUER,
    client_id: process.env.WORKOS_CLIENT_ID,
    sub: account.id,
    email: account.email,
    email_verified: account.email_verified,
    sid: `session_${account.id}`,
    iat: now,
    auth_time: now,
    exp: now + 3600,
  });
  const unsigned = `${encode({ alg: jwk.alg, kid: jwk.kid })}.${payload}`;
  const token = `${unsigned}.${sign('sha256', Buffer.from(unsigned), privateKey).toString('base64url')}`;
  sessions.set(`Bearer ${token}`, account);
  return sendJson(response, {
    user: account,
    access_token: token,
    refresh_token: 'fixture-refresh-token',
    authentication_method,
  });
}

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
    const provider = params.get('provider');
    const scenario = request.headers['x-fixture-auth'];
    const googleChallenge = provider === 'GoogleOAuth' && scenario === 'verify-google';
    const result = googleChallenge
      ? 'verification-required'
      : provider === 'authkit' && scenario
        ? scenario
        : 'google';
    callback.searchParams.set('state', params.get('state'));
    callback.searchParams.set('code', `${result}.${params.get('code_challenge')}`);
    if (googleChallenge) {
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
  if (url.pathname === '/user_management/users') {
    if (request.method === 'GET') {
      const account = accounts.get(url.searchParams.get('email'));
      return sendJson(response, {
        data: account ? [account.user] : [],
        list_metadata: { before: null, after: null },
      });
    }
    const { email, password, first_name, last_name } = await json(request);
    if (password === 'weak') return sendJson(response, { code: 'password_strength_error' }, 422);
    if (accounts.has(email)) return sendJson(response, { code: 'user_already_exists' }, 409);
    if (!email?.endsWith('@example.test') || password !== fixturePassword) {
      return response.writeHead(422).end('{}');
    }
    return sendJson(response, createAccount(email, first_name, last_name).user, 201);
  }
  const resend = /^\/user_management\/users\/([^/]+)\/email_verification\/send$/.exec(url.pathname);
  if (request.method === 'POST' && resend) {
    const account = [...accounts.values()].find(({ user }) => user.id === resend[1]);
    if (!account || account.user.email_verified) return response.writeHead(400).end('{}');
    if (++account.resendRequests > 1)
      return response.writeHead(429, { 'Retry-After': '0' }).end('{}');
    return sendJson(response, { user: account.user });
  }
  if (request.method === 'POST' && request.url === '/user_management/authenticate') {
    try {
      const { code, code_verifier, grant_type, pending_authentication_token, email, password } =
        await json(request);
      if (grant_type === 'password') {
        const account = accounts.get(email);
        if (!account || password !== fixturePassword) return response.writeHead(400).end('{}');
        if (account.user.email_verified) return authenticate(response, account.user, 'Password');
        const pendingToken = randomUUID();
        pendingVerifications.set(pendingToken, account);
        return sendJson(
          response,
          {
            code: 'email_verification_required',
            pending_authentication_token: pendingToken,
          },
          400,
        );
      }
      if (grant_type === 'urn:workos:oauth:grant-type:email-verification:code') {
        const account = pendingVerifications.get(pending_authentication_token);
        if (!account || account.user.email_verified || code !== '123456') {
          return response.writeHead(400).end('{}');
        }
        pendingVerifications.delete(pending_authentication_token);
        account.user.email_verified = true;
        return authenticate(response, account.user, 'Password');
      }
      const [result, challenge] = code.split('.');
      if (challenge !== createHash('sha256').update(code_verifier).digest('base64url')) {
        throw new Error('Invalid fixture code verifier');
      }
      if (result === 'verification-required') {
        return sendJson(response, { code: 'email_verification_required' }, 400);
      }
      if (result === 'new-password') {
        const email = 'hosted@example.test';
        const account = accounts.get(email) ?? createAccount(email, undefined, undefined, true);
        return authenticate(response, account.user, 'Password');
      }
      if (result === 'verify-google') {
        return authenticate(
          response,
          { ...user, id: 'user_google', email: 'google@example.test' },
          'GoogleOAuth',
        );
      }
      if (result === 'existing-password') return authenticate(response, user, 'Password');
      if (result === 'google') return authenticate(response, user, 'GoogleOAuth');
      return response.writeHead(400).end('{}');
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
  const authenticated = sessions.get(request.headers.authorization);
  const existingOnly = url.pathname === '/api/session/existing';
  if (
    authenticated &&
    request.method === 'GET' &&
    (url.pathname === '/api/session' || existingOnly)
  ) {
    if (existingOnly && !workspaceOwners.has(authenticated.id)) {
      return response.writeHead(412).end('{}');
    }
    if (!authenticated.email_verified || authenticated.email === 'uninvited@example.test') {
      return response.writeHead(403).end('{}');
    }
    workspaceOwners.add(authenticated.id);
    return response.end(JSON.stringify({ ok: true }));
  }
  if (authenticated?.id === user.id) {
    if (request.method === 'GET' && request.url === '/api/session/access') {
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
