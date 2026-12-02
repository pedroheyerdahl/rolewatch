'use client';

import { useQuery } from '@tanstack/react-query';
import { api } from './api-client';

type Counts = { total: number; inbox: number; screened_out: number };
type History = { consider: Counts; skip: Counts };
type Ranking = { evaluated: number; pairwise_accuracy: number | null; inbox_evaluated: number;
  inbox_accuracy: number | null; recency_accuracy: number | null };
type Response = { history: History; ranking: Ranking };
const percent = (value: number) => (value * 100).toFixed(1) + '%';

export default function RankingHistory() {
  const { data, error, isFetching, isPending, refetch } = useQuery({
    queryKey: ['ranking-history'],
    queryFn: ({ signal }) => api<Response>('baseline', { signal }),
  });
  const history = data?.history;
  const ranking = data?.ranking;

  return <section className="page-section baseline-page">
    <p className="section-intro">Compare Rolewatch’s screening with the jobs you applied to or explicitly skipped.</p>
    {error && <p className="error" role="alert">{error.message}
      <button className="quiet" disabled={isFetching} onClick={() => void refetch()}>Reload</button></p>}
    {isPending && <p role="status">Loading ranking history…</p>}
    {history && <section className="baseline-posting">
      <h2>Application history</h2>
      <table className="baseline-history">
        <thead><tr><th scope="col">Your decision</th><th scope="col">Total</th><th scope="col">In inbox</th>
          <th scope="col">Screened out</th><th scope="col">No comparable screening</th></tr></thead>
        <tbody>{(['consider', 'skip'] as const).map((key) => {
          const count = history[key];
          return <tr key={key}><th scope="row">{key === 'consider' ? 'Applied' : 'Skipped'}</th>
            <td>{count.total}</td><td>{count.inbox}</td><td>{count.screened_out}</td>
            <td>{count.total - count.inbox - count.screened_out}</td></tr>;
        })}</tbody>
      </table>
      <p>Applications include interviews, offers and employer rejections. Jobs with no recorded decision stay out of these totals.</p>
    </section>}
    {ranking && (ranking.pairwise_accuracy !== null || ranking.inbox_accuracy !== null) && <section className="baseline-posting">
      <h2>Ranking comparison</h2>
      {ranking.pairwise_accuracy !== null && <p>Across {ranking.evaluated} past decisions, the ranking placed an applied role above a skipped role
        {' '}{percent(ranking.pairwise_accuracy)} of the time, with half credit for ties. Each employer was held out of training for its evaluation.</p>}
      {ranking.inbox_accuracy !== null && ranking.recency_accuracy !== null && <p>Among {ranking.inbox_evaluated} previously surfaced jobs,
        {' '}the calibrated order scored {percent(ranking.inbox_accuracy)} on this measure. Sorting by first-seen date scored {percent(ranking.recency_accuracy)}.</p>}
    </section>}
  </section>;
}
