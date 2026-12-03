import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from './api-client';
import { WorkspaceIcon } from './workspace-icon';

type Frequency = 'paused' | 'daily' | 'weekly';
type Schedule = {
  mode: 'daily' | 'weekly';
  times: string[];
  weekdays?: number[];
  timezone: string | null;
};
const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const timeZones = Intl.supportedValuesOf('timeZone');

function describe(schedule: Schedule) {
  if (schedule.mode === 'weekly')
    return `Searches on ${schedule.weekdays?.map((day) => days[day]).join(', ')} at ${schedule.times[0]}.`;
  return schedule.times.length
    ? `Scheduled daily at ${schedule.times.join(', ')}.`
    : 'Scheduled searches are paused.';
}

export function SearchSchedule() {
  const queryClient = useQueryClient();
  const { data: saved, error: loadError, refetch } = useQuery(apiQuery<Schedule>('schedule'));
  const [draft, setDraft] = useState<
    Partial<Pick<Schedule, 'times' | 'weekdays' | 'timezone'>> & { frequency: Frequency }
  >();
  const form = draft ?? {
    times: saved?.times,
    weekdays: saved?.weekdays,
    timezone: saved?.timezone,
    frequency: saved?.mode === 'weekly' ? 'weekly' : saved?.times.length ? 'daily' : 'paused',
  };
  const { frequency, weekdays = [] } = form;
  const zone = form.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const zones = [
    ...new Set(['UTC', ...timeZones, zone, ...(saved?.timezone ? [saved.timezone] : [])]),
  ].sort();
  const times = form.times?.length ? form.times : ['09:00'];

  const save = useMutation({
    mutationFn: () => {
      const request =
        frequency === 'weekly'
          ? { mode: frequency, times: [times[0]], weekdays }
          : { mode: 'daily', times: frequency === 'paused' ? [] : times };
      return send<Schedule>('schedule', 'PUT', { ...request, timezone: zone });
    },
    onSuccess: async (schedule) => {
      await queryClient.cancelQueries({ queryKey: ['schedule'] });
      queryClient.setQueryData(['schedule'], schedule);
      setDraft(undefined);
    },
  });
  const error = loadError;

  return (
    <section className="page-section schedule" aria-label="Search schedule">
      {!saved && !error && <p role="status">Loading schedule…</p>}
      {saved && <p role="status">{describe(saved)}</p>}
      {error && (
        <div className="error" role="alert">
          {error.message}
          <button type="button" className="quiet" onClick={() => void refetch()}>
            Retry
          </button>
        </div>
      )}
      {saved && (
        <form
          onChange={() => save.reset()}
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          <fieldset className="form-controls" disabled={save.isPending}>
            <label>
              Frequency
              <select
                className="control-picker"
                value={frequency}
                onChange={(event) =>
                  setDraft({ ...form, frequency: event.target.value as Frequency })
                }
              >
                <option value="paused">Paused</option>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
              </select>
            </label>
            <label>
              Time zone
              <select
                value={zone}
                onChange={(event) => setDraft({ ...form, timezone: event.target.value })}
              >
                {zones.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            {frequency === 'weekly' && (
              <fieldset className="schedule-days">
                <legend>Days of the week</legend>
                {days.map((day, index) => (
                  <label className="check-option" key={day}>
                    <input
                      type="checkbox"
                      checked={weekdays.includes(index)}
                      onChange={(event) =>
                        setDraft({
                          ...form,
                          weekdays: event.target.checked
                            ? [...weekdays, index]
                            : weekdays.filter((value) => value !== index),
                        })
                      }
                    />
                    {day}
                  </label>
                ))}
              </fieldset>
            )}
            {(frequency === 'daily' || frequency === 'weekly') &&
              (frequency === 'daily' ? times : times.slice(0, 1)).map((value, index) => (
                <div key={index} className="schedule-time">
                  <label>
                    {frequency === 'daily' ? `Time ${index + 1}` : 'Time'}
                    <input
                      type="time"
                      value={value}
                      required
                      onChange={(event) =>
                        setDraft({
                          ...form,
                          times: times.map((at, i) => (i === index ? event.target.value : at)),
                        })
                      }
                    />
                  </label>
                  {frequency === 'daily' && times.length > 1 && (
                    <button
                      type="button"
                      className="quiet"
                      aria-label={`Remove time ${index + 1}`}
                      onClick={() =>
                        setDraft({ ...form, times: times.filter((_, i) => i !== index) })
                      }
                    >
                      Remove
                    </button>
                  )}
                </div>
              ))}
            {frequency === 'daily' && (
              <button
                type="button"
                className="quiet"
                disabled={times.length >= 24}
                onClick={() => setDraft({ ...form, times: [...times, ''] })}
              >
                Add time
              </button>
            )}
            <div className="schedule-actions">
              <button disabled={frequency === 'weekly' && !weekdays.length}>
                {save.isPending ? 'Saving…' : 'Save schedule'}
              </button>
              {save.error && (
                <span className="error" role="alert">
                  {save.error.message}
                </span>
              )}
              {save.isSuccess && (
                <p className="notice save-feedback" role="status">
                  <span className="feedback-check">
                    <WorkspaceIcon name="check" />
                  </span>
                  Schedule saved.
                </p>
              )}
            </div>
          </fieldset>
        </form>
      )}
    </section>
  );
}
