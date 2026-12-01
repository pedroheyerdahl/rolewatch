import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, send } from './api-client';

type Schedule = { times: string[] };

export function SearchSchedule() {
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [times, setTimes] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void api<Schedule>('schedule').then(saved => {
      setSchedule(saved);
      setTimes(saved.times.join(', '));
    }).catch(reason => setError(reason instanceof Error ? reason.message : 'Could not load schedule.'));
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage('');
    setError('');
    const values = times.split(',').map(value => value.trim()).filter(Boolean);
    if (values.some(value => !/^([01]\d|2[0-3]):[0-5]\d$/.test(value))) {
      setError('Enter times as HH:MM, separated by commas.');
      return;
    }
    setBusy(true);
    try {
      const saved = await send<Schedule>('schedule', 'PUT', { times: values });
      setSchedule(saved);
      setTimes(saved.times.join(', '));
      setMessage('Schedule saved.');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save schedule.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="page-section schedule" aria-labelledby="schedule-title">
    <h2 id="schedule-title">Search schedule</h2>
    {!schedule && !error && <p role="status">Loading schedule…</p>}
    {schedule && <p role="status">{schedule.times.length ? `Scheduled daily at ${schedule.times.join(', ')}.` : 'Scheduled searches are paused.'}</p>}
    {error && <p role="alert">{error}</p>}
    <form onSubmit={save}>
      <label>Daily times · São Paulo<input value={times} disabled={!schedule || busy} placeholder="08:00, 19:00"
        onChange={event => setTimes(event.target.value)} /></label>
      <p>Use 24-hour times separated by commas. Leave blank to pause scheduled searches.</p>
      <button disabled={busy || !schedule}>Save schedule</button>{message && <span role="status">{message}</span>}
    </form>
  </section>;
}
