import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from './api-client';

type Frequency = 'paused' | 'daily' | 'weekly' | 'saved';
type Schedule = {
  mode?: 'daily' | 'weekly' | 'interval' | 'once' | 'cron';
  times?: string[]; weekdays?: number[]; hours?: number;
  date?: string; next_run?: string; timezone?: string | null;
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
  const [draft, setDraft] = useState<Pick<Schedule, 'times' | 'weekdays' | 'timezone'> & { frequency: Frequency }>();
  const legacySchedule = saved?.mode && saved.mode !== 'daily' && saved.mode !== 'weekly';
  const form = draft ?? {
    times: saved?.times,
    weekdays: saved?.weekdays,
    timezone: saved?.timezone,
    frequency: legacySchedule ? 'saved' : saved?.mode === 'weekly' ? 'weekly' : saved?.times?.length ? 'daily' : 'paused',
  };
  const { frequency, weekdays = [] } = form;
  const zone = form.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const zones = [...new Set(['UTC', ...timeZones, zone, ...(saved?.timezone ? [saved.timezone] : [])])].sort();
  const times = form.times?.length ? form.times : ['09:00'];

  const save = useMutation({
    mutationFn: () => {
      if (frequency === 'saved') throw new Error('Choose Daily, Weekly, or Paused to replace the saved schedule.');
      const request: Schedule = frequency === 'weekly'
        ? { mode: frequency, times: [times[0]], weekdays }
        : { times: frequency === 'paused' ? [] : times };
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
          {legacySchedule && <option value="saved">Keep saved schedule</option>}
          <option value="paused">Paused</option>
          <option value="daily">Daily</option>
          <option value="weekly">Weekly</option>
        </select>
      </label>
      {frequency !== 'saved' && <label>Time zone
        <select value={zone} onChange={event => setDraft({ ...form, timezone: event.target.value })}>
          {zones.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>}
      {frequency === 'weekly' && <fieldset className="schedule-days">
        <legend>Days of the week</legend>
        {days.map((day, index) => <label key={day}>
          <input type="checkbox" checked={weekdays.includes(index)} onChange={event =>
            setDraft({ ...form, weekdays: event.target.checked ? [...weekdays, index] : weekdays.filter(value => value !== index) })} />
          {day}
        </label>)}
      </fieldset>}
      {(frequency === 'daily' || frequency === 'weekly') &&
        (frequency === 'daily' ? times : times.slice(0, 1)).map((value, index) => <div key={index} className="schedule-time">
          <label>{frequency === 'daily' ? `Time ${index + 1}` : 'Time'}
            <input type="time" value={value} required
              onChange={event => setDraft({ ...form, times: times.map((at, i) => i === index ? event.target.value : at) })} />
          </label>
          {frequency === 'daily' && times.length > 1 && <button type="button" className="quiet"
            aria-label={`Remove time ${index + 1}`} onClick={() => setDraft({ ...form, times: times.filter((_, i) => i !== index) })}>Remove</button>}
        </div>)}
      {frequency === 'daily' && <button type="button" className="quiet" disabled={times.length >= 24}
        onClick={() => setDraft({ ...form, times: [...times, ''] })}>Add time</button>}
      <div className="schedule-actions">
        <button disabled={frequency === 'saved' || (frequency === 'weekly' && !weekdays.length)}>Save schedule</button>
        {save.error && <span className="error" role="alert">{save.error.message}</span>}
        {save.isSuccess && <span className="notice" role="status">Schedule saved.</span>}
      </div>
    </fieldset></form>}
  </section>;
}
