import { expect, test } from '@playwright/test';

test('opens the first job without a second fetch and tracks an application', async ({ page, request }) => {
  const created = await request.post('/api/runs', { data: { kind: 'demo' } });
  expect(created.ok()).toBe(true);
  const { id } = await created.json();
  await expect.poll(async () => {
    const runs = await (await request.get('/api/runs?workspace=demo')).json();
    return runs.find(run => run.id === id)?.phase;
  }, { timeout: 30_000 }).toBe('ready');

  const browse = '/api/jobs/browse?workspace=demo&queue=all';
  const { jobs } = await (await request.get(browse)).json();
  const atlas = jobs.find(job => job.company === 'Atlas Data');
  expect(atlas).toBeDefined();
  const application = `/api/jobs/${atlas.id}/application?workspace=demo`;
  const requested = [];
  await page.route('**/api/jobs/**', route => {
    const url = new URL(route.request().url());
    requested.push(url.pathname);
    url.searchParams.set('workspace', 'demo');
    return route.continue({ url: url.href });
  });

  try {
    const prefetched = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/api/jobs/browse' && url.searchParams.has('include_first_detail');
    });
    await page.goto('/');
    const detail = page.getByRole('complementary', { name: 'Job details' });
    const { first_detail } = await (await prefetched).json();
    await expect(detail.getByRole('heading', { name: first_detail.title })).toBeVisible();
    expect(requested).not.toContain(`/api/jobs/${first_detail.id}`);

    const card = page.getByRole('button', { name: /Atlas Data.*Staff Data Platform Engineer/ });
    await card.click();
    await expect(detail.getByRole('link', { name: 'View job description' }))
      .toHaveAttribute('href', 'https://demo.rolewatch.test/jobs/data');
    await detail.getByRole('button', { name: 'Mark applied' }).click();
    await expect(detail.getByRole('combobox', { name: 'Job status' })).toHaveValue('Submitted');
    await expect(card).toHaveCount(0);
    await page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Applications' }).click();
    await expect(card).toContainText('Status updated');
  } finally {
    const restored = await request.put(application, { data: { status: atlas.status } });
    expect(restored.ok()).toBe(true);
  }
});
