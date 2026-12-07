import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const web = fileURLToPath(new URL('../../', import.meta.url));
const port = Number(process.argv[2] || 32620);
if (!Number.isInteger(port) || port < 1024 || port > 65534) {
  throw new Error('Choose a preview port between 1024 and 65534.');
}
const url = `http://127.0.0.1:${port}`;
const fixturePort = port + 1;
const options = {
  cwd: web,
  stdio: 'inherit',
  env: {
    ...process.env,
    NODE_ENV: 'development',
    RAILWAY_ENVIRONMENT_ID: '',
    ROLEWATCH_AUTH_MODE: 'workos',
    ROLEWATCH_INVITE_ONLY: 'false',
    ROLEWATCH_AUTH_CALLBACK_URL: `${url}/auth/callback`,
    ROLEWATCH_SOCIAL_PROVIDERS: 'google',
    ROLEWATCH_ONBOARDING_PREVIEW: '1',
    UMAMI_WEBSITE_ID: '',
    WORKOS_CLIENT_ID: 'client_test',
    WORKOS_ISSUER: 'https://api.workos.com/',
    WORKOS_API_KEY: 'sk_test_fixture',
    WORKOS_COOKIE_PASSWORD: 'rolewatch-ci-fixture-cookie-password',
    WORKOS_API_HOSTNAME: '127.0.0.1',
    WORKOS_API_HTTPS: 'false',
    WORKOS_API_PORT: String(fixturePort),
    ROLEWATCH_TEST_WORKOS_HOST: '127.0.0.1',
    API_ORIGIN: `http://127.0.0.1:${fixturePort}`,
  },
};

console.log(`Rolewatch onboarding preview: ${url}`);
const children = [
  spawn(process.execPath, ['tests/fixtures/workos.mjs'], options),
  spawn(
    process.execPath,
    ['node_modules/next/dist/bin/next', 'dev', '--webpack', '-H', '127.0.0.1', '-p', String(port)],
    options,
  ),
];

let stopping = false;
function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  process.exitCode = code;
  children.forEach((child) => child.kill());
}

for (const child of children) {
  child.once('error', (error) => {
    console.error(error);
    stop(1);
  });
  child.once('exit', (code) => stop(code ?? 1));
}
process.on('SIGINT', () => stop());
process.on('SIGTERM', () => stop());
