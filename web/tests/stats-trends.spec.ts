import { expect, test } from '@playwright/test';
import { emptyMetadata } from './responses.mjs';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/jobs/metadata?*', (route) => route.fulfill({ json: emptyMetadata }));
});

test('traces outcomes and aligns volume bars after changing the date range', async ({ page }) => {
  await page.route('**/api/stats/applications?*', (route) => {
    const days = new URL(route.request().url()).searchParams.get('days');
    const active = days === '30' ? 1 : 3;
    return route.fulfill({
      json: {
        applications: active + 1,
        undated: 0,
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
                { date: '2026-11-01', count: active },
                { date: '2026-12-01', count: 1 },
              ]
            : [{ date: '2026-11-30', count: active + 1 }],
        volume_unit: days === 'all' ? 'month' : 'week',
      },
    });
  });
  await page.goto('/app?view=runs');
  await page.getByRole('button', { name: 'Collapse navigation' }).click();
  const report = page.getByRole('link', { name: 'Stats & Trends' });
  await report.click();
  await expect(report).toHaveAttribute('aria-current', 'page');
  const range = page.getByRole('combobox', { name: 'Application date range' });
  await range.selectOption('30');
  await page.getByRole('button', { name: 'Rejected, 1 application' }).click();
  await expect(page.getByText('Rejected: 1 of 2 applications')).toBeVisible();
  await range.selectOption('all');
  await expect(page.getByRole('heading', { name: 'Applications by month' })).toBeVisible();
  const [bar, date] = await Promise.all([
    page.locator('.stats-volume-bars span').last().boundingBox(),
    page.locator('.stats-volume-dates span').last().boundingBox(),
  ]);
  expect(Math.abs(bar!.x + bar!.width - date!.x - date!.width)).toBeLessThanOrEqual(1);
});

test('retains verified skills after a batch error and continues on retry', async ({ page }) => {
  let analyzed = 0;
  await page.route('**/api/stats/skills?*', (route) => {
    if (route.request().method() === 'POST') {
      analyzed += 1;
      return route.fulfill({
        json: {
          saved: 1,
          more: analyzed === 2,
          analysis_error:
            analyzed === 1 ? 'Some posting evidence could not be verified.' : undefined,
        },
      });
    }
    const group = {
      applications: 3,
      available: 3,
      analyzed,
      skills: analyzed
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
    return route.fulfill({
      json: {
        has_profile: true,
        model_available: true,
        all: group,
        roles: [{ ...group, id: 'data engineer', title: 'Data Engineer' }],
      },
    });
  });

  await page.goto('/app?view=stats');
  await page.getByRole('button', { name: 'Skills', exact: true }).click();
  await page.getByRole('button', { name: 'Analyze skills' }).click();
  await expect(page.getByText('1 of 3 applied postings analyzed')).toBeVisible();
  const skillsPanel = page.getByRole('region', { name: 'Skills for your target roles' });
  await expect(skillsPanel.getByRole('alert')).toContainText(
    'Some posting evidence could not be verified.',
  );
  expect(analyzed).toBe(1);
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText('3 of 3 applied postings analyzed')).toBeVisible();
  await page.getByRole('button', { name: 'Data Engineer 3' }).click();
  await page.getByRole('button', { name: /Airflow.*Not in profile/ }).click();
  await expect(page.getByText('Build an Airflow DAG with retries.')).toBeVisible();
  await expect(page.getByText('Own Airflow workflows.')).toBeVisible();
});

test('keeps small Sankey outcomes inside the chart on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await page.route('**/api/stats/applications?*', (route) =>
    route.fulfill({
      json: {
        applications: 64,
        undated: 0,
        interview_or_later: 1,
        offers: 0,
        outcomes: [
          { label: 'Active', count: 61 },
          { label: 'Rejected', count: 1 },
          { label: 'Declined', count: 1 },
          { label: 'Unknown', count: 1 },
        ],
        flow: [
          { stage: 'Submitted', counts: [61, 1, 0, 0] },
          { stage: 'Interview', counts: [0, 0, 1, 0] },
          { stage: 'Stage unknown', counts: [0, 0, 0, 1] },
        ],
        volume: [],
        volume_unit: 'week',
      },
    }),
  );

  await page.goto('/app?view=stats');
  const unknown = page.getByRole('button', { name: 'Unknown, 1 application' });
  await expect(unknown).toBeVisible();
  const chart = await page.getByRole('img').boundingBox();
  const label = await unknown.boundingBox();
  expect(chart).not.toBeNull();
  expect(label).not.toBeNull();
  expect(label!.y + label!.height).toBeLessThanOrEqual(chart!.y + chart!.height + 1);
});
