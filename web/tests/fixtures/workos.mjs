import { generateKeyPairSync, sign } from 'node:crypto';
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
  sub: user.id,
  sid: 'session_fixture',
  auth_time: now,
  exp: now + 3600,
});
const unsigned = `${encode({ alg: jwk.alg, kid: jwk.kid })}.${payload}`;
const token = `${unsigned}.${sign('sha256', Buffer.from(unsigned), privateKey).toString('base64url')}`;
const invitations = new Set();
const emailed = new Set();
const requests = new Map();

createServer(async (request, response) => {
  response.setHeader('Content-Type', 'application/json');
  if (request.url === `/sso/jwks/${process.env.WORKOS_CLIENT_ID}`) {
    return response.end(JSON.stringify({ keys: [jwk] }));
  }
  if (request.method === 'POST' && request.url === '/user_management/authenticate') {
    try {
      const { code, code_verifier } = await json(request);
      if (code !== 'browser-test-code' || !code_verifier) throw new Error('Invalid fixture code');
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
          pending_invitations: [...invitations],
          emailed_invitations: [...emailed],
          invite_requests: [...requests.values()],
          providers: { openai: { calls: 0, limit: null }, exa: { calls: 0, limit: null } },
        }),
      );
    }
    if (request.method === 'POST' && request.url === '/api/admin/invitations') {
      const { email, send_email } = await json(request);
      const firstApproval = !invitations.has(email);
      invitations.add(email);
      requests.delete(email);
      if (send_email && !(firstApproval && email.startsWith('retry-'))) emailed.add(email);
      return response.end(
        JSON.stringify({
          email,
          status: 'ready',
          email_sent: send_email ? emailed.has(email) : undefined,
        }),
      );
    }
    if (request.method === 'POST' && request.url === '/api/admin/invite-requests/decline') {
      const { email } = await json(request);
      requests.delete(email);
      return response.end(JSON.stringify({ declined: true }));
    }
  }
  response.writeHead(404).end('{}');
}).listen(Number(process.env.WORKOS_API_PORT), '127.0.0.1');
