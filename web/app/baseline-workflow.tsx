'use client';

import { useEffect, useState } from 'react';
import { api } from './api-client';

type Counts = { total: number; inbox: number; screened_out: number };
type History = { consider: Counts; skip: Counts };
type Ranking = { evaluated: number; pairwise_accuracy: number | null; inbox_evaluated: number;
  inbox_accuracy: number | null; recency_accuracy: number | null };
type Response = { history: History; ranking: Ranking };
const percent = (value: number) => (value * 100).toFixed(1) + '%';

export default function BaselineWorkflow() {
  const [data, setData] = useState<Response | null>(null);
  const history = data?.history;
  const ranking = data?.ranking;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  async function loadHistory() {
    setLoading(true);
    setError('');
    try { setData(await api<Response>('baseline')); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load the baseline'); }
    finally { setLoading(false); }
  }

  useEffect(() => { void loadHistory(); }, []);

  return <section className="page-section baseline-page">
    <h1>Matching baseline</h1>
    <p className="section-intro">Compare Rolewatch’s screening with the jobs you applied to or explicitly skipped.</p>
    {error && <p className="error" role="alert">{error}
      <button className="quiet" disabled={loading} onClick={() => void loadHistory()}>Reload</button></p>}
    {loading && <p role="status">Loading baseline…</p>}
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
    {ranking && <section className="baseline-posting">
      <h2>Review order</h2>
      <p>Rolewatch uses title patterns from your applications and skips to order eligible jobs. Newer postings come first when scores tie.</p>
      {ranking.pairwise_accuracy !== null && <p>Across {ranking.evaluated} past decisions, the ranking placed an applied role above a skipped role
        {' '}{percent(ranking.pairwise_accuracy)} of the time, with half credit for ties. Each employer was held out of training for its evaluation.</p>}
      {ranking.inbox_accuracy !== null && ranking.recency_accuracy !== null && <p>Among {ranking.inbox_evaluated} previously surfaced jobs,
        {' '}the calibrated order scored {percent(ranking.inbox_accuracy)} on this measure. Sorting by first-seen date scored {percent(ranking.recency_accuracy)}.</p>}
    </section>}
  </section>;
}
