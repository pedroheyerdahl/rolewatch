import { expect, test } from '@playwright/test';
import { chooseOption } from './choose-option';
import { emptyMetadata } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
});

test('explores application flows and volume after changing the date range', async ({ page }) => {
  await page.route('**/api/stats/applications?*', (route) => {
    const days = new URL(route.request().url()).searchParams.get('days');
    const active = days === '30' ? 1 : 3;
    return route.fulfill({
      json: {
        applications: active + 1,
        undated: 2,
        interview_or_later: 1,
        offers: 0,
        outcomes: [
          { label: 'Active', count: active },
          { label: 'Rejected', count: 1 },
          { label: 'Declined', count: 0 },
          { label: 'Unknown', count: 0 },
        ],
        flow: [
          { stage: 'Submitted', counts: [active, 0, 0, 0] },
          { stage: 'Interview', counts: [0, 1, 0, 0] },
        ],
        volume:
          days === 'all'
            ? [
                { date: '2026-12-01', count: active },
                { date: '2026-12-02', count: 1 },
              ]
            : [
                { date: '2026-11-28', count: 0 },
                { date: '2026-11-29', count: active },
                { date: '2026-11-30', count: 1 },
              ],
      },
    });
  });
  await page.goto('/skipped');
  await page.getByRole('button', { name: 'Collapse navigation' }).click();
  const report = page.getByRole('link', { name: 'Stats & Trends' });
  await report.click();
  await expect(report).toHaveAttribute('aria-current', 'page');
  const range = page.getByRole('combobox', { name: 'Application date range' });
  await expect(page.getByText('2 applications have no recorded date.')).toBeVisible();
  await chooseOption(range, 'Last 30 days');
  const flow = page.getByRole('region', { name: 'Application flow' });
  const rejected = flow.getByRole('button', { name: 'Rejected, 1 application' });
  await rejected.click();
  await expect(flow.locator('.stats-band-selected')).toHaveCount(1);
  await rejected.hover();
  await expect(flow.getByRole('tooltip')).toHaveCount(0);
  await expect(flow.getByText('Rejected: 1 of 2 applications')).toBeVisible();
  const volume = page.getByRole('region', { name: 'Applications by day' });
  const chart = volume.getByRole('application', { name: 'Application counts by day' });
  const count = volume.getByRole('tooltip');
  await volume.locator('.stats-volume-bar').last().hover();
  await expect(count).toHaveText('1');
  await expect(volume.locator('.recharts-tooltip-cursor')).toHaveCount(0);
  await range.hover();
  await expect(count).toBeHidden();
  await chart.focus();
  await expect(count).toHaveText('0');
  await chart.press('ArrowRight');
  await expect(count).toHaveText('1');
  await chooseOption(range, 'All time');
  await expect(
    page.getByText('Undated applications are excluded from the volume chart.'),
  ).toBeVisible();
  await expect(volume.getByText('Dec 2', { exact: true })).toBeVisible();
  await volume.locator('.stats-volume-bar').last().hover();
  await expect(count).toHaveText('1');
});

test('retains verified skills after a batch error and continues on retry', async ({ page }) => {
  let analyzed = 0;
  let allTimeReads = 0;
  const batchPeriods: (string | null)[] = [];
  const firstBatch = Promise.withResolvers<void>();
  const staleReport = Promise.withResolvers<void>();
  await page.route('**/api/stats/skills?*', async (route) => {
    const days = new URL(route.request().url()).searchParams.get('days');
    if (route.request().method() === 'POST') {
      const batch = batchPeriods.push(days);
      if (batch === 1) await firstBatch.promise;
      analyzed += 1;
      return route.fulfill({
        json: {
          saved: 1,
          more: batch === 1,
          analysis_error: batch === 2 ? 'Some posting evidence could not be verified.' : undefined,
        },
      });
    }
    const applications = days === '30' ? 0 : 3;
    const analyzedInRange = applications ? analyzed : 0;
    const group = {
      applications,
      available: applications,
      analyzed: analyzedInRange,
      skills: analyzedInRange
        ? [
            {
              id: 'airflow',
              name: 'Airflow',
              postings: 1,
              fit: 'missing',
              profile_evidence: [],
              suggestion: 'Build an Airflow DAG with retries.',
              examples: [
                {
                  id: 'data',
                  company: 'Example',
                  title: 'Data Engineer',
                  quote: 'Own Airflow workflows.',
                },
              ],
            },
          ]
        : [],
    };
    if (days === 'all' && ++allTimeReads === 1) await staleReport.promise;
    return route.fulfill({
      json: {
        has_profile: true,
        model_available: true,
        all: group,
        roles: applications ? [{ ...group, id: 'data engineer', title: 'Data Engineer' }] : [],
      },
    });
  });

  await page.goto('/stats');
  await page.getByRole('button', { name: 'Skills', exact: true }).click();
  await page.getByRole('button', { name: 'Analyze skills' }).click();
  const range = page.getByRole('combobox', { name: 'Application date range' });
  try {
    await chooseOption(range, 'Last 30 days');
    await expect(page.getByText('No applications in this period.')).toBeVisible();
    await expect(
      page.getByRole('button', { name: 'Analyzing skills (Last 90 days)…' }),
    ).toBeDisabled();
    await chooseOption(range, 'All time');
    await expect.poll(() => allTimeReads).toBe(1);
    firstBatch.resolve();
    await expect(page.getByText('2 of 3 applied postings analyzed')).toBeVisible();
  } finally {
    firstBatch.resolve();
    staleReport.resolve();
  }
  await chooseOption(range, 'Last 90 days');
  const skillsPanel = page.getByRole('region', { name: 'Skills for your target roles' });
  await expect(skillsPanel.getByRole('alert')).toContainText(
    'Some posting evidence could not be verified.',
  );
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText('3 of 3 applied postings analyzed')).toBeVisible();
  expect(batchPeriods).toEqual(['90', '90', '90']);
  await page.getByRole('button', { name: 'Data Engineer 3' }).click();
  await page.getByRole('button', { name: /Airflow.*Not in profile/ }).click();
  await expect(page.getByText('Build an Airflow DAG with retries.')).toBeVisible();
  await expect(page.getByText('Own Airflow workflows.')).toBeVisible();
});

test.describe('on a narrow touch screen', () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 780 } });

  test('keeps labels readable and charts interactive on a narrow screen', async ({
    page,
    context,
    baseURL,
  }) => {
    await page.route('**/api/stats/applications?*', (route) =>
      route.fulfill({
        json: {
          applications: 132,
          undated: 0,
          interview_or_later: 2,
          offers: 1,
          outcomes: [
            { label: 'Active', count: 129 },
            { label: 'Rejected', count: 1 },
            { label: 'Declined', count: 1 },
            { label: 'Unknown', count: 1 },
          ],
          flow: [
            { stage: 'Submitted', counts: [127, 1, 0, 0] },
            { stage: 'Recruiter screen', counts: [1, 0, 0, 0] },
            { stage: 'Interview', counts: [0, 0, 1, 0] },
            { stage: 'Offer', counts: [1, 0, 0, 0] },
            { stage: 'Stage unknown', counts: [0, 0, 0, 1] },
          ],
          volume: Array.from({ length: 90 }, (_, index) => ({
            date: new Date(Date.UTC(2026, 8, 2 + index)).toISOString().slice(0, 10),
            count: index >= 87 && index <= 88 ? 66 : 0,
          })),
        },
      }),
    );

    await page.goto('/stats');
    const flow = page.getByRole('group', { name: 'Application flow chart' });
    const submitted = flow.locator('.stats-flow-label').filter({ hasText: 'Submitted' });
    const count = submitted.getByText('128', { exact: true });
    await expect(count).toBeVisible();
    const countBox = (await count.boundingBox())!;
    const statusNode = (await flow
      .locator('rect:has(+ foreignObject button)')
      .first()
      .boundingBox())!;
    expect(countBox.x + countBox.width).toBeLessThanOrEqual(statusNode.x);

    const unknown = flow.getByRole('button', { name: 'Unknown, 1 application' });
    const chart = (await flow.boundingBox())!;
    const label = (await unknown.boundingBox())!;
    expect(label.y + label.height).toBeLessThanOrEqual(chart.y + chart.height + 1);
    await unknown.tap();
    await expect(page.getByText('Unknown: 1 of 132 applications')).toBeVisible();

    const volume = page.getByRole('region', { name: 'Applications by day' });
    const date = volume.getByText('Nov 29', { exact: true });
    await expect(date).toHaveCount(0);
    const bars = volume.locator('.stats-volume-bar');
    await expect(bars).toHaveCount(2);
    const [left, right] = await Promise.all([
      bars.first().boundingBox(),
      bars.last().boundingBox(),
    ]);
    expect(Math.abs(right!.x - left!.x - left!.width)).toBeLessThan(0.05);
    await bars.last().tap();
    await expect(volume.getByRole('tooltip')).toHaveText('66');
    await expect(date).toBeVisible();
    for (const [locale, recruiterScreen] of [
      ['pt-BR', 'Triagem com recrutador'],
      ['es', 'Entrevista con reclutador'],
    ]) {
      await context.addCookies([{ name: 'rolewatch-locale', value: locale, url: baseURL! }]);
      await page.reload();
      await expect(page.locator('html')).toHaveAttribute('lang', locale);
      const labels = page.locator('.stats-flow-label, .stats-flow-outcome');
      await expect(labels).toHaveCount(10);
      // Measure the translated labels, which are longer than the English fallback.
      await expect(labels.filter({ hasText: recruiterScreen })).toHaveCount(1);
      const overflowing = await labels.evaluateAll((elements) =>
        elements.flatMap((element) => {
          const range = document.createRange();
          range.selectNodeContents(element);
          const text = range.getBoundingClientRect();
          const box = element.closest('foreignObject')!.getBoundingClientRect();
          return text.right > box.right + 1 ||
            text.top < box.top - 1 ||
            text.bottom > box.bottom + 1
            ? [element.textContent]
            : [];
        }),
      );
      expect(overflowing).toEqual([]);
    }
  });
});
