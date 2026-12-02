import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, send } from './api-client';

type Frequency = 'paused' | 'daily' | 'weekly' | 'interval' | 'once' | 'cron';
type Schedule = {
  mode?: Exclude<Frequency, 'paused'>; times?: string[]; weekdays?: number[]; hours?: number;
  date?: string; expression?: string; next_run?: string;
};
const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const zone = 'America/Sao_Paulo';

function describe(schedule: Schedule) {
  if (schedule.mode === 'interval') {
    const repeat = schedule.hours === 1 ? 'every hour' : `every ${schedule.hours} hours`;
    return `Searches ${repeat} starting on ${schedule.date} at ${schedule.times?.[0]}.`;
  }
  if (schedule.mode === 'weekly') return `Searches on ${schedule.weekdays?.map(day => days[day]).join(', ')} at ${schedule.times?.[0]}.`;
  if (schedule.mode === 'once') return `One-time search on ${schedule.date} at ${schedule.times?.[0]}.`;
  if (schedule.mode === 'cron') {
    const next = new Intl.DateTimeFormat('en', { timeZone: zone, dateStyle: 'medium', timeStyle: 'short' });
    return schedule.next_run ? `Next scheduled search ${next.format(new Date(schedule.next_run))}.` : 'Cron schedule enabled.';
  }
  return schedule.times?.length ? `Scheduled daily at ${schedule.times.join(', ')}.` : 'Scheduled searches are paused.';
}

export function SearchSchedule() {
  const [saved, setSaved] = useState<Schedule | null>(null);
  const [frequency, setFrequency] = useState<Frequency>('paused');
  const [times, setTimes] = useState(['09:00']);
  const [weekdays, setWeekdays] = useState<number[]>([]);
  const [hours, setHours] = useState('2');
  const [date, setDate] = useState('');
  const [expression, setExpression] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const today = new Intl.DateTimeFormat('en-CA', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(new Date());
  const needsDate = frequency === 'once' || frequency === 'interval';

  function apply(schedule: Schedule) {
    setSaved(schedule);
    setFrequency(schedule.mode ?? (schedule.times?.length ? 'daily' : 'paused'));
    setTimes(schedule.times?.length ? schedule.times : ['09:00']);
    setWeekdays(schedule.weekdays ?? []);
    setHours(String(schedule.hours ?? 2));
    setDate(schedule.date ?? '');
    setExpression(schedule.expression ?? '');
  }

  useEffect(() => {
    void api<Schedule>('schedule').then(apply)
      .catch(reason => setError(reason instanceof Error ? reason.message : 'Could not load schedule.'));
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage('');
    setError('');
    setBusy(true);
    try {
      let request: Schedule;
      if (frequency === 'weekly') request = { mode: frequency, times: [times[0]], weekdays };
      else if (frequency === 'interval') request = { mode: frequency, hours: Number(hours), times: [times[0]], date };
      else if (frequency === 'once') request = { mode: frequency, times: [times[0]], date };
      else if (frequency === 'cron') request = { mode: frequency, expression };
      else request = { times: frequency === 'paused' ? [] : times };
      apply(await send<Schedule>('schedule', 'PUT', request));
      setMessage('Schedule saved.');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save schedule.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="page-section schedule" aria-labelledby="schedule-title">
    <h2 id="schedule-title">Search schedule</h2>
    <p>Times are in São Paulo.</p>
    {!saved && !error && <p role="status">Loading schedule…</p>}
    {saved && <p role="status">{describe(saved)}</p>}
    {error && <p role="alert">{error}</p>}
    {saved && <form onSubmit={save}>
      <label>Frequency
        <select value={frequency} disabled={busy} onChange={event => setFrequency(event.target.value as Frequency)}>
          <option value="paused">Paused</option>
          <option value="daily">Daily</option>
          <option value="weekly">Weekly</option>
          <option value="interval">Every N hours</option>
          <option value="once">Once</option>
          <option value="cron">Cron</option>
        </select>
      </label>
      {frequency === 'weekly' && <fieldset className="schedule-days">
        <legend>Days of the week</legend>
        {days.map((day, index) => <label key={day}>
          <input type="checkbox" checked={weekdays.includes(index)} disabled={busy} onChange={event =>
            setWeekdays(event.target.checked ? [...weekdays, index] : weekdays.filter(value => value !== index))} />
          {day}
        </label>)}
      </fieldset>}
      {frequency === 'interval' && <label>Hours between searches
        <input type="number" min="1" max="24" required value={hours}
          onChange={event => setHours(event.target.value)} disabled={busy} />
      </label>}
      {needsDate && <label>{frequency === 'interval' ? 'First search date' : 'Date'}
        <input type="date" value={date} min={date === saved.date ? undefined : today}
        required disabled={busy} onChange={event => setDate(event.target.value)} /></label>}
      {(frequency === 'daily' || frequency === 'weekly' || needsDate) &&
        (frequency === 'daily' ? times : times.slice(0, 1)).map((value, index) => <div key={index} className="schedule-time">
          <label>{frequency === 'daily' ? `Time ${index + 1}` : frequency === 'interval' ? 'First search time' : 'Time'}
            <input type="time" value={value} required disabled={busy}
              onChange={event => setTimes(times.map((at, i) => i === index ? event.target.value : at))} />
          </label>
          {frequency === 'daily' && times.length > 1 && <button type="button" className="quiet" disabled={busy}
            aria-label={`Remove time ${index + 1}`} onClick={() => setTimes(times.filter((_, i) => i !== index))}>Remove</button>}
        </div>)}
      {frequency === 'daily' && <button type="button" className="quiet" disabled={busy || times.length >= 24}
        onClick={() => setTimes([...times, ''])}>Add time</button>}
      {frequency === 'cron' && <>
        <label>Cron expression
          <input value={expression} onChange={event => setExpression(event.target.value)} disabled={busy}
            required maxLength={160} spellCheck={false} autoCapitalize="off" aria-describedby="cron-format" />
        </label>
        <p id="cron-format">Enter the minute, hour, day of month, month, and day of week.
          For example, <code>0 9 * * MON-FRI</code> runs weekdays at 09:00.</p>
      </>}
      <div className="schedule-actions">
        <button disabled={busy || (frequency === 'weekly' && !weekdays.length)}>Save schedule</button>
        {message && <span role="status">{message}</span>}
      </div>
    </form>}
  </section>;
}
