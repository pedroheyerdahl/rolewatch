import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium, devices, expect } from '@playwright/test';
import { browseResponse, emptyMetadata, pollingJob, runSummary } from './responses.mjs';

const inboxUrl = new URL('/inbox', process.env.ROLEWATCH_BROWSER_URL ?? 'http://localhost:3039')
  .href;
const output = resolve(process.argv[2] ?? 'data/inbox-review');

const platformJob = {
  ...pollingJob,
  id: 'northline-platform',
  title: 'Senior Data Platform Engineer',
  company: 'Northline Systems',
  location: 'Remote · Brazil and Latin America',
  salary: 'US$110,000–140,000 per year',
  posted_at: '2026-11-28T12:00:00Z',
  posting_url: 'https://example.com/jobs/northline-platform',
  outcome: 'strong',
  reason: 'Own ingestion pipelines and the warehouse that supports product and finance reporting.',
  fit: { role: 'target', requirements: 'met', location: 'eligible', pay: 'at_or_above_minimum' },
  profile_facts: [{ id: 'warehouse', text: 'Designed and maintained analytics warehouses.' }],
  evidence: [{ quote: 'Design and operate the analytics warehouse.', fact_ids: ['warehouse'] }],
  uncertainties: ['Confirm how many hours of overlap the team expects with Pacific time.'],
};

const uncertainJob = {
  ...pollingJob,
  id: 'aster-analytics',
  title: 'Staff Analytics Engineer, Customer Data and Revenue Operations',
  company: 'Aster Research Cooperative',
  location: 'Remote · hiring countries unconfirmed',
  salary: null,
  posted_at: '2026-11-27T12:00:00Z',
  posting_url: 'https://example.com/jobs/aster-analytics',
  outcome: 'plausible',
  reason: 'Build shared revenue models and help teams agree on how to measure retention.',
  fit: { role: 'target', requirements: 'gaps', location: 'unknown', pay: 'unknown' },
  uncertainties: ['Confirm whether the employer can hire in Brazil and what pay range applies.'],
};

const submittedJob = {
  ...platformJob,
  id: 'meridian-analytics',
  title: 'Analytics Engineer',
  company: 'Meridian Works',
  posting_url: 'https://example.com/jobs/meridian-analytics',
  status: 'Submitted',
  status_changed_at: '2026-11-30T12:00:00Z',
  next_action: 'Follow up with the recruiter',
};

async function mockInbox(page) {
  await page.route('**/api/runs/latest*', (route) => route.fulfill({ json: runSummary(false) }));
  await page.route('**/api/jobs/metadata?*', (route) => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    return route.fulfill({
      json: {
        ...emptyMetadata,
        total: queue === 'review' ? 2 : 1,
        totals: { review: 2, applications: 1, skipped: 0, screened_out: 0 },
      },
    });
  });
  await page.route('**/api/jobs/browse?*', (route) => {
    const queue = new URL(route.request().url()).searchParams.get('queue');
    const jobs =
      queue === 'review'
        ? [platformJob, uncertainJob]
        : queue === 'applications'
          ? [submittedJob]
          : [];
    return route.fulfill({ json: browseResponse(jobs) });
  });
  for (const job of [platformJob, uncertainJob, submittedJob]) {
    await page.route(`**/api/jobs/${job.id}`, (route) => route.fulfill({ json: job }));
  }
}

async function capture(page, file) {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: resolve(output, file),
    animations: 'disabled',
    scale: 'css',
    style: 'nextjs-portal { display: none; }',
  });
}

await mkdir(output, { recursive: true });
const browser = await chromium.launch();
try {
  for (const colorScheme of ['light', 'dark']) {
    for (const [size, device] of [
      ['desktop', { viewport: { width: 1440, height: 900 } }],
      ['phone', devices['Pixel 7']],
    ]) {
      const page = await browser.newPage({
        ...device,
        colorScheme,
        locale: 'en-US',
        timezoneId: 'UTC',
        reducedMotion: 'reduce',
      });
      try {
        await mockInbox(page);
        await page.goto(inboxUrl);
        const queue = page.getByRole('region', { name: 'Job inbox' });
        const card = queue.getByRole('button', { name: /Senior Data Platform Engineer/ });
        const detail = page.getByRole('complementary', { name: 'Job details' });
        await expect(
          queue.getByRole('button', { name: /Customer Data and Revenue Operations/ }),
        ).toBeVisible();
        if (size === 'phone') {
          await capture(page, `${colorScheme}-phone-queue.png`);
          await card.click();
          await expect(detail.getByRole('heading', { name: platformJob.title })).toBeVisible();
          await detail.evaluate((panel) => panel.scrollIntoView({ block: 'start' }));
          await capture(page, `${colorScheme}-phone-details.png`);
        } else {
          await expect(detail.getByRole('heading', { name: platformJob.title })).toBeVisible();
          await capture(page, `${colorScheme}-desktop-inbox.png`);
          await page.getByRole('link', { name: /^Applications/ }).click();
          await expect(detail.getByRole('heading', { name: submittedJob.title })).toBeVisible();
          await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue(
            'Submitted',
          );
          await capture(page, `${colorScheme}-desktop-applications.png`);
        }
      } finally {
        await page.close();
      }
    }
  }
} finally {
  await browser.close();
}
console.log(`Saved inbox review captures to ${output}`);
