export const pollingJob = {
  id: 'polling-fixture',
  version: 'a'.repeat(64),
  title: 'Data Engineer',
  company: 'Example',
  status: 'Not applied yet',
  fit: null,
  evidence: [],
  profile_facts: [],
  uncertainties: [],
};

export const browseResponse = (jobs) => ({ jobs, total: jobs.length });
export const emptyMetadata = { totals: {}, facets: { title: [], place: [], status: [] } };

export const runSummary = (watching) => ({
  watching,
  latest: {
    phase: 'ready',
    created_at: '2026-11-24T12:00:00Z',
    finished_at: null,
    source_failure_count: 0,
  },
});
