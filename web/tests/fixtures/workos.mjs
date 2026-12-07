import { spawn } from 'node:child_process';
import { createHash, generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { buffer, json, text } from 'node:stream/consumers';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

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
  searches: 0,
  matches: 0,
  latest_search: null,
  applications: 0,
  openai_calls: 127,
  input_tokens: 945038,
  output_tokens: 99630,
  openai_estimated_dollars: 0.704,
  exa_calls: 73,
  exa_estimated_dollars: 0.767,
};
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'browser-test', alg: 'RS256' };
const encode = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
const sessions = new Map();
const workspaceOwners = new Set([user.id]);
const searchBriefs = new Map();
const profiles = new Map();
const previewSearches = new Map();
const previewJobs = new Map();
const onboardingPreview = process.env.ROLEWATCH_ONBOARDING_PREVIEW === '1';
const countryNames = onboardingPreview
  ? JSON.parse(
      readFileSync(new URL('../../../server/rolewatch/countries.json', import.meta.url), 'utf8'),
    ).names
  : { BR: 'Brazil', US: 'United States' };
const invitations = new Map();
const requests = new Map();
const accounts = new Map([[user.email, { user, resendRequests: 0 }]]);
const authorizationCodes = new Map();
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

function previewData(request) {
  return new Promise((resolve, reject) => {
    const envFile = new URL('../../../.env', import.meta.url);
    const envArgs =
      request.action === 'resume' && existsSync(envFile)
        ? ['--env-file', fileURLToPath(envFile)]
        : [];
    const child = spawn(
      'uv',
      [
        'run',
        '--locked',
        ...envArgs,
        '--python',
        '3.12',
        '--directory',
        '../server',
        'python',
        '-m',
        'tests.onboarding_preview',
      ],
      {
        stdio: ['pipe', 'pipe', 'ignore'],
      },
    );
    let output = '';
    child.stdout.setEncoding('utf8').on('data', (chunk) => {
      output += chunk;
    });
    child.stdin.on('error', reject);
    child.on('error', reject);
    child.on('close', (code) => {
      if (code !== 0) {
        reject(new Error('Couldn’t load live onboarding data'));
        return;
      }
      try {
        resolve(JSON.parse(output));
      } catch (error) {
        reject(error);
      }
    });
    child.stdin.end(JSON.stringify(request));
  });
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
  if (request.method === 'POST' && url.pathname === '/api/onboarding/search') {
    const { profile_draft, ...criteria } = await json(request);
    try {
      const posting = {
        key: 'fixture:data-engineer',
        title: 'Data Engineer',
        company: 'Test Employer',
        location: 'Brazil',
        workplace: 'remote',
        salary: 'Not disclosed',
        url: 'https://job-boards.greenhouse.io/wikimedia/jobs/8346045',
        description: 'Build data platforms.',
      };
      const { postings, opening } = onboardingPreview
        ? await previewData({ action: 'search', criteria, skills: profile_draft?.skills ?? [] })
        : {
            postings: [posting],
            opening: { ...posting, matched_title: posting.title, matched_skills: [] },
          };
      if (!postings.length) return sendJson(response, { search_id: null, opening: null });
      const search_id = randomUUID();
      previewSearches.set(search_id, { criteria, postings, profileDraft: profile_draft });
      return sendJson(response, { search_id, opening });
    } catch {
      return sendJson(response, { detail: 'Employer boards couldn’t load.' }, 503);
    }
  }
  if (request.method === 'POST' && url.pathname === '/api/onboarding/resume') {
    const content = await buffer(request);
    if (content.length > 5 * 1024 * 1024)
      return sendJson(response, { detail: 'Choose a résumé up to 5 MB.' }, 413);
    try {
      const filename = decodeURIComponent(request.headers['x-resume-name'] ?? 'Résumé');
      const profile = onboardingPreview
        ? await previewData({
            action: 'resume',
            type: request.headers['content-type'],
            content: content.toString('base64'),
            filename,
          })
        : {
            filename,
            skills: ['Python'],
            languages: ['English'],
            work_history: [
              {
                id: 'data-engineer',
                title: 'Data Engineer',
                company: 'Test Employer',
                period: '',
                responsibilities: [],
              },
              { id: 'missing-title', title: '', company: 'Earlier Employer', responsibilities: [] },
            ],
            education: [
              { id: 'education', name: 'Computer Science', organization: '', period: '' },
            ],
            certifications: [
              { id: 'certification', name: 'Cloud Practitioner', organization: '', period: '' },
            ],
          };
      return sendJson(response, profile, profile.status ?? 200);
    } catch {
      return sendJson(
        response,
        { detail: 'Résumé autofill is temporarily unavailable. Try again in a moment.' },
        503,
      );
    }
  }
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
    } else if (onboardingPreview && params.get('state')?.startsWith('rolewatch.social.register.')) {
      signedInUser = createAccount(
        `preview-${randomUUID()}@example.test`,
        'Preview',
        'Candidate',
        true,
      ).user;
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
  if (request.method === 'GET' && url.pathname === '/api/countries') {
    return sendJson(response, { countries: countryNames });
  }
  const authenticated = sessions.get(request.headers.authorization);
  if (
    authenticated &&
    request.method === 'PUT' &&
    url.pathname.startsWith('/api/onboarding/search/')
  ) {
    const matched = previewSearches.get(url.pathname.split('/').at(-1));
    if (!matched || (matched.owner && matched.owner !== authenticated.id))
      return sendJson(response, {}, 404);
    if (!matched.owner) {
      matched.owner = authenticated.id;
      if (url.searchParams.get('import_profile') !== 'false')
        searchBriefs.set(authenticated.id, matched.criteria);
      if (matched.profileDraft && url.searchParams.get('import_profile') !== 'false') {
        const { filename, skills, languages, work_history, education, certifications } =
          matched.profileDraft;
        profiles.set(authenticated.id, {
          facts: skills.map((skill, index) => ({ id: `skill-${index}`, text: `Skill: ${skill}` })),
          languages,
          work_history,
          education,
          certifications,
          resume: { filename },
        });
        delete matched.profileDraft;
      }
      matched.jobs = matched.postings.map((posting) => ({
        id: createHash('sha256').update(posting.key).digest('hex').slice(0, 24),
        title: posting.title,
        company: posting.company,
        location: posting.location,
        salary: posting.salary,
        posting_url: posting.url,
        description: posting.description,
        version: 'onboarding-fixture',
        status: 'Not applied yet',
        posting_status: null,
        outcome: 'queued',
        reason: '',
        evidence: [],
        profile_facts: [],
        uncertainties: [],
        has_live_source: true,
        has_current_assessment: true,
      }));
      previewJobs.set(authenticated.id, matched.jobs);
    }
    return sendJson(response, { opening_id: matched.jobs[0]?.id ?? null });
  }
  if (authenticated && request.method === 'GET' && previewJobs.has(authenticated.id)) {
    const jobs = previewJobs.get(authenticated.id);
    const job = jobs.find((item) => url.pathname === `/api/jobs/${item.id}`);
    if (job) return sendJson(response, job);
    if (url.pathname === '/api/jobs' || url.pathname === '/api/jobs/browse')
      return sendJson(response, { jobs, has_more: false, inbox_revision: '1' });
    if (url.pathname === '/api/jobs/metadata')
      return sendJson(response, {
        total: jobs.length,
        facets: { title: [], place: [], status: [] },
        totals: { review: jobs.length },
      });
    if (url.pathname === '/api/runs/latest')
      return sendJson(response, {
        latest: null,
        active_run_id: null,
        watching: false,
        polling: false,
        inbox_revision: '1',
        onboarding: {
          brief_saved: true,
          has_evidence: profiles.has(authenticated.id),
          search_completed: true,
          hidden: true,
        },
      });
    if (url.pathname === '/api/session/access') return sendJson(response, { is_admin: false });
  }
  if (authenticated && url.pathname === '/api/criteria') {
    if (request.method === 'PUT') {
      const brief = await json(request);
      if (url.searchParams.get('initialize') === 'true' && searchBriefs.has(authenticated.id)) {
        return sendJson(response, searchBriefs.get(authenticated.id));
      }
      searchBriefs.set(authenticated.id, brief);
      return sendJson(response, brief);
    }
    if (request.method === 'GET') {
      return sendJson(
        response,
        searchBriefs.get(authenticated.id) ?? { residence: null, skills: [] },
      );
    }
  }
  if (authenticated && request.method === 'GET' && url.pathname === '/api/profile') {
    return sendJson(response, profiles.get(authenticated.id) ?? { facts: [], languages: [] });
  }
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
  if (authenticated?.id === user.id) {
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
          workspace_limit: null,
          invitations: [...invitations].map(([email, state]) => ({
            email,
            ...state,
            source: requests.get(email)?.source,
          })),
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
