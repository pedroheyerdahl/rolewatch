import { readFileSync } from 'node:fs';
import ashby from './jobmaxxing/ashby.mjs';
import greenhouse from './jobmaxxing/greenhouse.mjs';
import lever from './jobmaxxing/lever.mjs';
try {
  const source = JSON.parse(readFileSync(0, 'utf8'));
  const u = new URL(source.url);
  const config = {
    ashby: [['api.ashbyhq.com'], /^\/posting-api\/job-board\/([^/]+)\/?$/],
    greenhouse: [['boards-api.greenhouse.io'], /^\/v1\/boards\/([^/]+)\/jobs\/?$/],
    lever: [['api.lever.co', 'api.eu.lever.co'], /^\/v0\/postings\/([^/]+)\/?$/],
  }[source.kind];
  const board = config && u.pathname.match(config[1]);
  if (u.protocol !== 'https:' || u.username || u.password || u.port || !config || !config[0].includes(u.hostname) || !board) throw Error('Unsupported public ATS endpoint');
  const providers = { ashby, greenhouse, lever };
  const entry = { name: source.company || source.name, careers_url: `https://jobs.${source.kind === 'ashby' ? 'ashbyhq.com' : 'lever.co'}/${board[1]}` };
  if (source.kind === 'greenhouse') entry.api = u.href;
  const jobs = await providers[source.kind].fetch(entry, { fetchJson: async requested => {
    const endpoint = new URL(requested);
    if (source.kind === 'lever') endpoint.hostname = u.hostname;
    if (endpoint.hostname !== u.hostname) throw Error('Provider requested an unexpected host');
    const response = await fetch(endpoint.href, { redirect: 'error', signal: AbortSignal.timeout(25000), headers: { Accept: 'application/json' } });
    if (!response.ok) throw Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (source.kind === 'greenhouse' && (!Array.isArray(data.jobs) || data.jobs.some(j => !j.absolute_url))) throw Error('Invalid Greenhouse jobs response');
    return data;
  }});
  process.stdout.write(JSON.stringify({ collector: 'jobmaxxing', jobs: jobs.map(j => j.raw) }));
} catch (error) { process.stderr.write(error.message + '\n'); process.exitCode = 1; }
