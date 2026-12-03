import { generateKeyPairSync, sign } from 'node:crypto';
import { createServer } from 'node:http';

const user = { id: 'user_fixture', email: 'pilot@example.test', email_verified: true, first_name: 'Pilot', last_name: 'Tester' };
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'browser-test', alg: 'RS256' };
const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
const now = Math.floor(Date.now() / 1000);
const payload = encode({ iss: process.env.WORKOS_ISSUER, sub: user.id, sid: 'session_fixture', auth_time: now, exp: now + 3600 });
const unsigned = `${encode({ alg: jwk.alg, kid: jwk.kid })}.${payload}`;
const token = `${unsigned}.${sign('sha256', Buffer.from(unsigned), privateKey).toString('base64url')}`;

createServer(async (request, response) => {
  response.setHeader('Content-Type', 'application/json');
  if (request.url === `/sso/jwks/${process.env.WORKOS_CLIENT_ID}`) {
    response.end(JSON.stringify({ keys: [jwk] }));
  } else if (request.method === 'POST' && request.url === '/user_management/authenticate') {
    try {
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const { code, code_verifier } = JSON.parse(Buffer.concat(chunks).toString());
      if (code !== 'browser-test-code' || !code_verifier) throw new Error('Invalid fixture code');
      response.end(JSON.stringify({ user, access_token: token, refresh_token: 'fixture-refresh-token' }));
    } catch {
      response.writeHead(400).end('{}');
    }
  } else if (request.method === 'GET' && request.headers.authorization === `Bearer ${token}`
      && (request.url === '/api/session' || request.url === '/api/session/access')) {
    response.end(JSON.stringify({ is_admin: false }));
  } else {
    response.writeHead(404).end('{}');
  }
}).listen(Number(process.env.WORKOS_API_PORT), '127.0.0.1');
