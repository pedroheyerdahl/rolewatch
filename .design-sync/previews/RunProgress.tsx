import { RunProgress } from 'rolewatch-web';

type Run = Parameters<typeof RunProgress>[0]['run'];

const base: Omit<Run, 'id' | 'phase'> = {
  kind: 'search',
  error: null,
  created_at: '2026-12-07T08:00:00Z',
  finished_at: null,
  new_versions: 0,
  pending_assessments: 0,
  screening_budget_deferred: 0,
  screening_resumes_at: null,
  blocks_search: false,
  matches: 0,
  waiting_for_review: 0,
  source_checks: 0,
  postings: null,
  source_failures: [],
  current_assessment: null,
};

export function Collecting() {
  const run: Run = { ...base, id: 'r1', phase: 'collecting', source_checks: 38, postings: { new: 112, updated: 9 } };
  return <RunProgress run={run} latest busy={false} onCancel={() => {}} />;
}

export function Screening() {
  const run: Run = {
    ...base,
    id: 'r2',
    phase: 'screening',
    source_checks: 41,
    postings: { new: 126, updated: 12, reused: 30 },
    new_versions: 138,
    pending_assessments: 52,
    matches: 7,
    waiting_for_review: 3,
    current_assessment: { title: 'Senior Product Designer, Growth', company: 'Northwind Health' },
  };
  return <RunProgress run={run} latest busy={false} onCancel={() => {}} onScreeningPause={() => {}} />;
}

const complete = (() => {
  const run: Run = {
    ...base,
    id: 'r3',
    phase: 'ready',
    finished_at: '2026-12-07T08:42:00Z',
    source_checks: 41,
    postings: { new: 126, updated: 12, reused: 30 },
    new_versions: 138,
    matches: 11,
    waiting_for_review: 4,
  };
  return run;
})();

const partial = (() => {
  const run: Run = {
    ...base,
    id: 'r4',
    phase: 'partial',
    finished_at: '2026-12-06T19:15:00Z',
    source_checks: 40,
    postings: { new: 54 },
    new_versions: 54,
    matches: 2,
    source_failures: [
      { name: 'Greenhouse · Lumen Freight', error: '429 Too Many Requests', category: 'rate_limited' },
      { name: 'Workable · Tidewater Bank', error: 'Board removed', category: 'unavailable' },
    ],
  };
  return run;
})();

export function RecentRuns() {
  return (
    <section className="runs-page">
      <h2 className="run-history-label">Recent runs</h2>
      <RunProgress run={complete} latest busy={false} />
      <RunProgress run={partial} latest={false} busy={false} onRetry={() => {}} />
    </section>
  );
}
