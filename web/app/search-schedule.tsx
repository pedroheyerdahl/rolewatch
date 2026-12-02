import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from './api-client';

type Frequency = 'paused' | 'daily' | 'weekly' | 'interval' | 'once' | 'cron';
type Schedule = {
  mode?: Exclude<Frequency, 'paused'>; times?: string[]; weekdays?: number[]; hours?: number;
  date?: string; expression?: string; next_run?: string; timezone?: string | null;
};
const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const timeZones = Intl.supportedValuesOf('timeZone');

function describe(schedule: Schedule) {
  if (schedule.mode === 'interval') {
    const repeat = schedule.hours === 1 ? 'every hour' : `every ${schedule.hours} hours`;
    return `Searches ${repeat} starting on ${schedule.date} at ${schedule.times?.[0]}.`;
  }
  if (schedule.mode === 'weekly') return `Searches on ${schedule.weekdays?.map(day => days[day]).join(', ')} at ${schedule.times?.[0]}.`;
  if (schedule.mode === 'once') return `One-time search on ${schedule.date} at ${schedule.times?.[0]}.`;
  if (schedule.mode === 'cron') {
    const next = new Intl.DateTimeFormat('en', { timeZone: schedule.timezone ?? undefined, dateStyle: 'medium', timeStyle: 'short' });
    return schedule.next_run ? `Next scheduled search ${next.format(new Date(schedule.next_run))}.` : 'Cron schedule enabled.';
  }
  return schedule.times?.length ? `Scheduled daily at ${schedule.times.join(', ')}.` : 'Scheduled searches are paused.';
}

export function SearchSchedule() {
  const queryClient = useQueryClient();
  const { data: saved, error: loadError, refetch } = useQuery(apiQuery<Schedule>('schedule'));
  const [draft, setDraft] = useState<Omit<Schedule, 'hours'> & { frequency: Frequency; hours: string }>();
  const form = draft ?? {
    ...saved,
    hours: String(saved?.hours ?? 2),
    frequency: saved?.mode ?? (saved?.times?.length ? 'daily' : 'paused'),
  };
  const { frequency, weekdays = [], hours, date = '', expression = '' } = form;
  const zone = form.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const zones = [...new Set(['UTC', ...timeZones, zone, ...(saved?.timezone ? [saved.timezone] : [])])].sort();
  const times = form.times?.length ? form.times : ['09:00'];
  const today = new Intl.DateTimeFormat('en-CA', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(new Date());
  const needsDate = frequency === 'once' || frequency === 'interval';

  const save = useMutation({
    mutationFn: () => {
      let request: Schedule;
      if (frequency === 'weekly') request = { mode: frequency, times: [times[0]], weekdays };
      else if (frequency === 'interval') request = { mode: frequency, hours: Number(hours), times: [times[0]], date };
      else if (frequency === 'once') request = { mode: frequency, times: [times[0]], date };
      else if (frequency === 'cron') request = { mode: frequency, expression };
      else request = { times: frequency === 'paused' ? [] : times };
      return send<Schedule>('schedule', 'PUT', { ...request, timezone: zone });
    },
    onSuccess: async (schedule) => {
      await queryClient.cancelQueries({ queryKey: ['schedule'] });
      queryClient.setQueryData(['schedule'], schedule);
      setDraft(undefined);
    },
  });
  const error = loadError;

  return <section className="page-section schedule" aria-label="Search schedule">
    {!saved && !error && <p role="status">Loading schedule…</p>}
    {saved && <p role="status">{describe(saved)}</p>}
    {error && <div className="error" role="alert">{error.message}<button type="button" className="quiet" onClick={() => void refetch()}>Retry</button></div>}
    {saved && <form onChange={() => save.reset()} onSubmit={event => { event.preventDefault(); save.mutate(); }}><fieldset className="form-controls" disabled={save.isPending}>
      <label>Frequency
        <select value={frequency} onChange={event => setDraft({ ...form, frequency: event.target.value as Frequency })}>
          <option value="paused">Paused</option>
          <option value="daily">Daily</option>
          <option value="weekly">Weekly</option>
          <option value="interval">Every 1–24 hours</option>
          <option value="once">Once</option>
          <option value="cron">Cron</option>
        </select>
      </label>
      <label>Time zone
        <select value={zone} onChange={event => setDraft({ ...form, timezone: event.target.value })}>
          {zones.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      {frequency === 'weekly' && <fieldset className="schedule-days">
        <legend>Days of the week</legend>
        {days.map((day, index) => <label key={day}>
          <input type="checkbox" checked={weekdays.includes(index)} onChange={event =>
            setDraft({ ...form, weekdays: event.target.checked ? [...weekdays, index] : weekdays.filter(value => value !== index) })} />
          {day}
        </label>)}
      </fieldset>}
      {frequency === 'interval' && <label>Hours between searches
        <input type="number" min="1" max="24" required value={hours}
          onChange={event => setDraft({ ...form, hours: event.target.value })} />
      </label>}
      {needsDate && <label>{frequency === 'interval' ? 'First search date' : 'Date'}
        <input type="date" value={date} min={date === saved.date ? undefined : today}
        required onChange={event => setDraft({ ...form, date: event.target.value })} /></label>}
      {(frequency === 'daily' || frequency === 'weekly' || needsDate) &&
        (frequency === 'daily' ? times : times.slice(0, 1)).map((value, index) => <div key={index} className="schedule-time">
          <label>{frequency === 'daily' ? `Time ${index + 1}` : frequency === 'interval' ? 'First search time' : 'Time'}
            <input type="time" value={value} required
              onChange={event => setDraft({ ...form, times: times.map((at, i) => i === index ? event.target.value : at) })} />
          </label>
          {frequency === 'daily' && times.length > 1 && <button type="button" className="quiet"
            aria-label={`Remove time ${index + 1}`} onClick={() => setDraft({ ...form, times: times.filter((_, i) => i !== index) })}>Remove</button>}
        </div>)}
      {frequency === 'daily' && <button type="button" className="quiet" disabled={times.length >= 24}
        onClick={() => setDraft({ ...form, times: [...times, ''] })}>Add time</button>}
      {frequency === 'cron' && <>
        <label>Cron expression
          <input value={expression} onChange={event => setDraft({ ...form, expression: event.target.value })}
            required maxLength={160} spellCheck={false} autoCapitalize="off" aria-describedby="cron-format" />
        </label>
        <p id="cron-format">Enter the minute, hour, day of month, month, and day of week.
          For example, <code>0 9 * * MON-FRI</code> runs weekdays at 09:00.</p>
      </>}
      <div className="schedule-actions">
        <button disabled={frequency === 'weekly' && !weekdays.length}>Save schedule</button>
        {save.error && <span className="error" role="alert">{save.error.message}</span>}
        {save.isSuccess && <span className="notice" role="status">Schedule saved.</span>}
      </div>
    </fieldset></form>}
  </section>;
}
