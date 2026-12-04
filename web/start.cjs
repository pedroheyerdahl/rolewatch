const { spawn } = require('node:child_process');
const { mkdtempSync, readFileSync, rmSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');

const port = Number(process.env.PORT || 3000);
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error('PORT must be an integer between 1 and 65535');
}
const nextPort = port === 3001 ? 3002 : 3001;
const scratch = mkdtempSync(join(tmpdir(), 'rolewatch-nginx-'));
process.on('exit', () => rmSync(scratch, { recursive: true, force: true }));

const configPath = join(scratch, 'nginx.conf');
const config = readFileSync(join(__dirname, 'nginx.conf'), 'utf8')
  .replaceAll('PUBLIC_PORT', String(port))
  .replaceAll('NEXT_PORT', String(nextPort))
  .replace('UPLOAD_CLIENT_HEADER', process.env.RAILWAY_ENVIRONMENT_ID ? '$http_x_real_ip' : '""');
writeFileSync(configPath, config);

const options = { cwd: __dirname, stdio: 'inherit' };
const nextCommand = require.resolve('next/dist/bin/next');
const children = [
  spawn(
    process.execPath,
    [nextCommand, 'start', '-H', '127.0.0.1', '-p', String(nextPort)],
    options,
  ),
  spawn('nginx', ['-c', configPath, '-g', 'daemon off;'], options),
];

let stopping = false;
function stop(code) {
  if (stopping) return;
  stopping = true;
  process.exitCode = code;
  for (const child of children) child.kill();
}

for (const child of children) {
  child.on('error', (error) => {
    console.error(error);
    stop(1);
  });
  child.on('exit', (code) => stop(code || 1));
}
process.on('SIGINT', () => stop(0));
process.on('SIGTERM', () => stop(0));
