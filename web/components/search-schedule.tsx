'use client';

import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from '../lib/api-client';
import { toggleValue } from './input-controls';
import { Popup } from './popup';
import { RetryAlert, SavedNotice } from './workflow-feedback';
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

function zoneSearchText(value: string) {
  return value
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .replace(/[_/]/g, ' ');
}

function TimeZonePicker({
  zone,
  zones,
  disabled,
  onSelect,
}: {
  zone: string;
  zones: string[];
  disabled: boolean;
  onSelect: (zone: string) => void;
}) {
  const [search, setSearch] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const options = useRef<HTMLDivElement>(null);
  const query = zoneSearchText(search.trim());
  const matches = [zone, ...zones.filter((name) => name !== zone)].filter((name) =>
    zoneSearchText(name).includes(query),
  );

  return (
    <div className="schedule-zone">
      <span>Time zone</span>
      <Popup
        className="location-picker"
        onToggle={(event) => {
          if (event.currentTarget.open) input.current?.focus();
          else setSearch('');
        }}
      >
        <summary
          aria-label={`Time zone: ${zone}`}
          aria-disabled={disabled || undefined}
          onClick={(event) => {
            if (disabled) event.preventDefault();
          }}
        >
          {zone}
          <WorkspaceIcon name="chevronDown" />
        </summary>
        <div className="popup-panel location-picker-options">
          <input
            ref={input}
            type="search"
            aria-label="Search time zones"
            placeholder="Search time zones"
            value={search}
            onChange={(event) => {
              event.stopPropagation();
              setSearch(event.target.value);
            }}
            onKeyDown={(event) => {
              if (event.key !== 'ArrowDown' && event.key !== 'Enter') return;
              event.preventDefault();
              const first = options.current?.querySelector('button');
              if (event.key === 'Enter' && matches.length === 1) first?.click();
              else first?.focus();
            }}
          />
          <div
            className="location-picker-list"
            role="group"
            aria-label="Time zones"
            tabIndex={-1}
            ref={options}
            onKeyDown={(event) => {
              if (!(event.target instanceof HTMLButtonElement)) return;
              const next =
                event.key === 'ArrowDown'
                  ? event.target.nextElementSibling
                  : event.key === 'ArrowUp'
                    ? event.target.previousElementSibling
                    : null;
              if (!(next instanceof HTMLButtonElement)) return;
              event.preventDefault();
              next.focus();
            }}
          >
            {matches.map((name) => (
              <button
                key={name}
                type="button"
                tabIndex={-1}
                aria-current={name === zone || undefined}
                onClick={(event) => {
                  const picker = event.currentTarget.closest('details');
                  if (picker) picker.open = false;
                  picker?.querySelector('summary')?.focus();
                  if (name !== zone) onSelect(name);
                }}
              >
                {name}
              </button>
            ))}
            {!matches.length && <p role="status">No matching time zones.</p>}
          </div>
        </div>
      </Popup>
    </div>
  );
}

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

  return (
    <section className="page-section schedule" aria-label="Search schedule">
      {!saved && !loadError && <p role="status">Loading schedule…</p>}
      {saved && <p role="status">{describe(saved)}</p>}
      {loadError && <RetryAlert error={loadError.message} onRetry={() => void refetch()} />}
      {saved && (
        <form
          onChange={() => save.reset()}
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          <fieldset
            className="form-controls"
            disabled={save.isPending}
            data-pending-action={save.isPending || undefined}
          >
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
            <TimeZonePicker
              zone={zone}
              zones={zones}
              disabled={save.isPending}
              onSelect={(timezone) => {
                save.reset();
                setDraft({ ...form, timezone });
              }}
            />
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
                          weekdays: toggleValue(weekdays, index, event.target.checked),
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
                data-unavailable={times.length >= 24 || undefined}
                onClick={() => setDraft({ ...form, times: [...times, ''] })}
              >
                Add time
              </button>
            )}
            <div className="schedule-actions">
              <button
                disabled={frequency === 'weekly' && !weekdays.length}
                aria-busy={save.isPending || undefined}
              >
                {save.isPending ? 'Saving…' : 'Save schedule'}
              </button>
              {save.error && (
                <span className="error" role="alert">
                  {save.error.message}
                </span>
              )}
              {save.isSuccess && <SavedNotice>Schedule saved.</SavedNotice>}
            </div>
          </fieldset>
        </form>
      )}
    </section>
  );
}
