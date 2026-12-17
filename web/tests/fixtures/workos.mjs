import { createHash, generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { createServer } from 'node:http';
import { json, text } from 'node:stream/consumers';
import { setTimeout as delay } from 'node:timers/promises';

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
  last_admin_action: {
    reason: 'https://support.example.test/case/' + 'aB3d5'.repeat(42),
    blocked: false,
    admin_subject: user.id,
    recorded_at: '2026-12-08T12:00:00Z',
  },
  matches: 0,
  opened_posts: 17,
  applications: 7,
  skipped: 4,
  openai_calls: 127,
  input_tokens: 945038,
  output_tokens: 99630,
  openai_estimated_dollars: 0.704,
  exa_calls: 73,
  exa_estimated_dollars: 1234.56,
};
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'browser-test', alg: 'RS256' };
const encode = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
const sessions = new Map();
const productFeedback = new Map();
let productFeedbackSeenId = 0;
const newFeedbackCount = () => productFeedback.size - productFeedbackSeenId;
const workspaceOwners = new Set([user.id]);
const invitations = new Map();
const requests = new Map();
const accounts = new Map([[user.email, { user, resendRequests: 0 }]]);
const authorizationCodes = new Map();
const guestPreviews = new Map();
const previewResumes = new Map();
const guestClaims = new Map();
const guestMatches = [
  {
    title: 'Data Engineer',
    company: 'Acme',
    location: 'Remote',
    salary: 'R$ 18,000 a month',
    work_location: { arrangement: 'remote', places: ['Brazil'] },
    needs_review: false,
    relationship: 'target',
    fit_reason: 'The role builds data pipelines using Python.',
  },
  {
    title: 'Analytics Engineer',
    company: 'Lumen Freight',
    location: 'Remote',
    salary: null,
    work_location: null,
    needs_review: true,
    relationship: 'adjacent',
    fit_reason: 'The role uses SQL but focuses on analytics and reporting.',
  },
];
const pendingVerifications = new Map();
const fixturePassword = 'Fixture password 74!';
const providerNames = new Map([
  ['authkit', 'Email'],
  ['GoogleOAuth', 'Google'],
  ['MicrosoftOAuth', 'Microsoft'],
  ['LinkedInOAuth', 'LinkedIn'],
  ['AppleOAuth', 'Apple'],
]);

function sendJson(response, body, status = 200) {
  return response.writeHead(status).end(JSON.stringify(body));
}

function normalizeEmail(email) {
  return String(email ?? '')
    .trim()
    .toLowerCase();
}

function passwordAccount(email, password) {
  if (password === fixturePassword) return accounts.get(normalizeEmail(email));
}

function createAccount(email, first_name = 'Pilot', last_name = 'Tester', email_verified = false) {
  const account = {
    user: { id: `user_${randomUUID()}`, email, first_name, last_name, email_verified },
    resendRequests: 0,
  };
  accounts.set(email, account);
  return account;
}

createAccount('hosted@example.test', undefined, undefined, true);

function authenticate(response, account, authentication_method) {
  const now = Math.floor(Date.now() / 1000);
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

function previewSignIn(response, url, provider, { verification = false, invalid = false } = {}) {
  const email = provider === 'authkit' && !verification;
  const title = verification
    ? 'Verify your email'
    : email
      ? 'Sign in with email'
      : `Continue with ${providerNames.get(provider)}`;
  const action = url.searchParams.toString().replaceAll('&', '&amp;');
  const fields = email
    ? `<label>Email address <input name="email" type="email" value="${user.email}" required></label>
      <label>Password <input name="password" type="password" required></label>`
    : `<p>Pilot Tester<br>${verification ? 'google@example.test' : user.email}</p>`;
  const button = verification ? 'Verify email' : email ? 'Sign in' : 'Continue as Pilot Tester';
  return response.writeHead(invalid ? 400 : 200, {
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
  }).end(`<!doctype html>
      <html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
      <title>${title} | Rolewatch preview</title>
      <style>
        :root { color-scheme: light dark; font: 16px system-ui; }
        main { max-width: 24rem; margin: 15vh auto 0; padding: 0 1.25rem; }
        form, label { display: grid; gap: .5rem; }
        form { gap: 1rem; }
        input, button { font: inherit; min-height: 2.5rem; }
      </style>
      <main>
        <p>Rolewatch local preview</p>
        <h1>${title}</h1>
        ${email ? '<p>Use test credentials for this form.</p>' : ''}
        ${invalid ? '<p role="alert">Enter a verified test email and the fixture password.</p>' : ''}
        <form method="post" action="?${action}" autocomplete="off">
          ${fields}
          <button type="submit">${button}</button>
        </form>
      </main></html>`);
}

createServer(async (request, response) => {
  response.setHeader('Content-Type', 'application/json');
  const url = new URL(request.url, 'http://localhost');
  if (url.pathname === '/user_management/authorize') {
    const params = url.searchParams;
    const callback = new URL(process.env.ROLEWATCH_AUTH_CALLBACK_URL);
    const provider = params.get('provider');
    const challenge = params.get('code_challenge');
    if (
      params.get('redirect_uri') !== callback.href ||
      params.get('code_challenge_method') !== 'S256' ||
      !providerNames.has(provider) ||
      !challenge
    ) {
      return response.writeHead(400).end('{}');
    }
    const googleChallenge = request.headers['x-fixture-auth'] === 'verify-google';
    const verification = provider === 'authkit' && googleChallenge;
    if (request.method === 'GET') return previewSignIn(response, url, provider, { verification });
    if (request.method !== 'POST' || request.headers.origin !== `http://${request.headers.host}`) {
      return response.writeHead(403).end('{}');
    }
    const withPassword = provider === 'authkit' && !verification;
    const method = withPassword ? 'Password' : verification ? 'GoogleOAuth' : provider;
    let signedInUser = user;
    if (withPassword) {
      const form = new URLSearchParams(await text(request));
      const account = passwordAccount(form.get('email'), form.get('password'));
      if (!account?.user.email_verified) {
        return previewSignIn(response, url, provider, { invalid: true });
      }
      signedInUser = account.user;
    } else if (verification) {
      signedInUser = { ...user, id: 'user_google', email: 'google@example.test' };
    }
    const needsVerification = provider === 'GoogleOAuth' && googleChallenge;
    const code = randomUUID();
    authorizationCodes.set(code, { challenge, method, signedInUser, needsVerification });
    setTimeout(() => authorizationCodes.delete(code), 600_000).unref();
    callback.searchParams.set('state', params.get('state'));
    callback.searchParams.set('code', code);
    return response.writeHead(303, { location: callback.href, 'Cache-Control': 'no-store' }).end();
  }
  if (request.method === 'GET' && url.pathname === '/user_management/sessions/logout') {
    const signIn = new URL('/sign-in', process.env.ROLEWATCH_AUTH_CALLBACK_URL).href;
    if (url.searchParams.get('return_to') !== signIn) return response.writeHead(400).end('{}');
    return response.writeHead(302, { location: signIn, 'Cache-Control': 'no-store' }).end();
  }
  if (request.url === `/sso/jwks/${process.env.WORKOS_CLIENT_ID}`) {
    return response.end(JSON.stringify({ keys: [jwk] }));
  }
  if (url.pathname === '/user_management/users') {
    if (request.method === 'GET') {
      const account = accounts.get(normalizeEmail(url.searchParams.get('email')));
      return sendJson(response, {
        data: account ? [account.user] : [],
        list_metadata: { before: null, after: null },
      });
    }
    const { email: submittedEmail, password, first_name, last_name } = await json(request);
    const email = normalizeEmail(submittedEmail);
    if (password === 'weak') return sendJson(response, { code: 'password_strength_error' }, 422);
    if (accounts.has(email)) return sendJson(response, { code: 'user_already_exists' }, 409);
    if (!email.endsWith('@example.test') || password !== fixturePassword) {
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
        const account = passwordAccount(email, password);
        if (!account) return response.writeHead(400).end('{}');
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
      const authorization = authorizationCodes.get(code);
      if (
        !authorization ||
        authorization.challenge !== createHash('sha256').update(code_verifier).digest('base64url')
      ) {
        throw new Error('Invalid fixture code verifier');
      }
      authorizationCodes.delete(code);
      const { needsVerification, signedInUser, method } = authorization;
      if (needsVerification) {
        return sendJson(response, { code: 'email_verification_required' }, 400);
      }
      return authenticate(response, signedInUser, method);
    } catch {
      response.writeHead(400).end('{}');
    }
    return;
  }
  if (request.method === 'POST' && request.url === '/internal/invite-requests') {
    const { email, source } = await json(request);
    if (!requests.has(email))
      requests.set(email, { email, source, requested_at: new Date().toISOString() });
    return response.writeHead(201).end(JSON.stringify({ ok: true }));
  }
  if (request.method === 'POST' && request.url === '/internal/product-feedback') {
    const { submission_id, message } = await json(request);
    if (!submission_id) return response.writeHead(422).end('{}');
    if (!productFeedback.has(submission_id)) {
      productFeedback.set(submission_id, {
        id: productFeedback.size + 1,
        message,
        received_at: new Date().toISOString(),
      });
    }
    return response.writeHead(201).end(JSON.stringify({ ok: true }));
  }
  if (request.method === 'GET' && url.pathname === '/api/countries') {
    return sendJson(response, { countries: { BR: 'Brazil', US: 'United States' } });
  }
  if (request.method === 'GET' && url.pathname === '/internal/guest-preview') {
    return sendJson(response, {
      countries: { BR: 'Brazil', US: 'United States' },
      title_limit: 5,
      focus_limit: 8,
    });
  }
  if (request.method === 'GET' && url.pathname === '/internal/guest-preview/status') {
    const previewId = url.searchParams.get('preview_id');
    return sendJson(response, { revision: guestPreviews.get(previewId)?.revision ?? null });
  }
  if (request.method === 'POST' && url.pathname === '/internal/guest-preview/resume') {
    await text(request);
    const preview_id = request.headers['x-preview-id'] || randomUUID();
    const resume_revision = randomUUID();
    guestPreviews.delete(preview_id);
    previewResumes.set(preview_id, resume_revision);
    return sendJson(response, {
      preview_id,
      resume_revision,
      titles: ['Data Engineer', 'Analytics Engineer', 'Data Analyst', 'Data Lead'],
      skills: ['Python', 'SQL'],
    });
  }
  if (request.method === 'POST' && url.pathname === '/internal/guest-preview') {
    const {
      preview_id = randomUUID(),
      answers,
      revision = randomUUID(),
      resume_revision,
    } = await json(request);
    const stream = request.headers.accept === 'application/x-ndjson';
    if (answers.titles.includes('Expired preview fixture')) return response.writeHead(410).end();
    if (resume_revision && previewResumes.get(preview_id) !== resume_revision)
      return response.writeHead(412).end();
    guestPreviews.set(preview_id, { answers, revision });
    if (answers.titles.includes('Preview response lost')) return response.destroy();
    if (stream) {
      response.writeHead(200, { 'content-type': 'application/x-ndjson' });
      response.write('{"type":"checking","checked":2}\n');
      await delay(750);
      return response.end(
        JSON.stringify({ type: 'result', status: 200, matches: guestMatches, revision }) + '\n',
      );
    }
    return sendJson(response, { preview_id, matches: guestMatches, revision });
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
    const inviteOnly = process.env.ROLEWATCH_INVITE_ONLY === 'true';
    if (
      !authenticated.email_verified ||
      (inviteOnly && authenticated.email === 'uninvited@example.test')
    ) {
      return response.writeHead(403).end('{}');
    }
    const open_signup_completed = !inviteOnly && !workspaceOwners.has(authenticated.id);
    workspaceOwners.add(authenticated.id);
    return response.end(JSON.stringify({ ok: true, open_signup_completed }));
  }
  if (
    authenticated &&
    request.method === 'POST' &&
    url.pathname === '/api/guest-preview/claim-selected'
  ) {
    const { preview_id, revision } = await json(request);
    const saved = guestPreviews.get(preview_id);
    const answers = revision && saved?.revision === revision ? saved.answers : null;
    guestClaims.set(authenticated.id, answers ?? null);
    return sendJson(response, { claimed: Boolean(answers) });
  }
  // Fixture only: what signup carried into the account.
  if (authenticated && request.method === 'GET' && url.pathname === '/api/guest-preview/claim') {
    return sendJson(response, guestClaims.get(authenticated.id) ?? null);
  }
  if (authenticated?.id === user.id) {
    if (request.method === 'GET' && url.pathname === '/api/admin/product-feedback') {
      const before = Number(url.searchParams.get('before') ?? Infinity);
      const entries = [...productFeedback.values()]
        .filter(({ id }) => id < before)
        .slice(-26)
        .reverse();
      return response.end(
        JSON.stringify({
          entries: entries.slice(0, 25),
          next_before: entries.length > 25 ? entries[24].id : null,
          new_count: newFeedbackCount(),
        }),
      );
    }
    if (request.method === 'PUT' && request.url === '/api/admin/product-feedback/seen') {
      const { through_id } = await json(request);
      if (!Number.isInteger(through_id) || through_id < 1 || through_id > productFeedback.size) {
        return response.writeHead(404).end('{}');
      }
      productFeedbackSeenId = Math.max(productFeedbackSeenId, through_id);
      return response.end(JSON.stringify({ new_count: newFeedbackCount() }));
    }
    if (request.method === 'GET' && request.url === '/api/session/access') {
      return response.end(JSON.stringify({ is_admin: true }));
    }
    if (request.method === 'POST' && url.pathname === '/api/profile/resume/preview') {
      const preview = await text(request);
      await delay(500);
      return response.end(JSON.stringify({ preview }));
    }
    if (request.method === 'GET' && request.url === '/api/admin/workspaces') {
      return response.end(
        JSON.stringify({
          workspaces: [workspace],
          invite_only: process.env.ROLEWATCH_INVITE_ONLY === 'true',
          occupied_seats: 1,
          workspace_limit: null,
          invitations: [...invitations].map(([email, state]) => ({
            email,
            ...state,
            source: requests.get(email)?.source,
          })),
          invite_requests: [...requests.values()].filter(({ email }) => !invitations.has(email)),
          spend: { today: 0, ceiling: 20, background: 0, background_ceiling: 15 },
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
