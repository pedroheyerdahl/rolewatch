'use client';

import { useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';

import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from '../lib/api-client';
import { toggleValue } from './input-controls';
import { Popup } from './popup';
import { ApiErrorText, RetryAlert, SavedNotice } from './workflow-feedback';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceSelect } from './workspace-select';

type Frequency = 'paused' | 'daily' | 'weekly';
type Schedule = {
  mode: 'daily' | 'weekly';
  times: string[];
  weekdays?: number[];
  timezone: string | null;
};
const days = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
] as const;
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
  const t = useT(settingsMessages);
  const [search, setSearch] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const options = useRef<HTMLDivElement>(null);
  const query = zoneSearchText(search.trim());
  const matches = [zone, ...zones.filter((name) => name !== zone)].filter((name) =>
    zoneSearchText(name).includes(query),
  );

  return (
    <div className="schedule-zone">
      <span>{t('Time zone')}</span>
      <Popup
        className="location-picker"
        onToggle={(event) => {
          if (event.currentTarget.open) input.current?.focus();
          else setSearch('');
        }}
      >
        <summary
          aria-label={t('Time zone: {zone}', { zone })}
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
            aria-label={t('Search time zones')}
            placeholder={t('Search time zones')}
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
            aria-label={t('Time zones')}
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
            {!matches.length && <p role="status">{t('No matching time zones.')}</p>}
          </div>
        </div>
      </Popup>
    </div>
  );
}

function describe(schedule: Schedule, t: ReturnType<typeof useT<typeof settingsMessages>>) {
  if (schedule.mode === 'weekly')
    return t('Searches on {days} at {time}.', {
      days: schedule.weekdays?.map((day) => t(days[day])).join(', ') || '',
      time: schedule.times[0],
    });
  return schedule.times.length
    ? t('Scheduled daily at {times}.', { times: schedule.times.join(', ') })
    : t('Scheduled searches are paused.');
}

export function SearchSchedule() {
  const t = useT(settingsMessages);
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
    <section className="page-section schedule" aria-label={t('Search schedule')}>
      {!saved && !loadError && <p role="status">{t('Loading schedule…')}</p>}
      {saved && <p role="status">{describe(saved, t)}</p>}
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
            <WorkspaceSelect<Frequency>
              label={t('Frequency')}
              disabled={save.isPending}
              value={frequency}
              onChange={(value) => {
                save.reset();
                setDraft({ ...form, frequency: value });
              }}
              options={[
                { value: 'paused', label: t('Paused') },
                { value: 'daily', label: t('Daily') },
                { value: 'weekly', label: t('Weekly') },
              ]}
            />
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
                <legend>{t('Days of the week')}</legend>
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
                    {t(day)}
                  </label>
                ))}
              </fieldset>
            )}
            {(frequency === 'daily' || frequency === 'weekly') &&
              (frequency === 'daily' ? times : times.slice(0, 1)).map((value, index) => (
                <div key={index} className="schedule-time">
                  <label>
                    {frequency === 'daily' ? t('Time {number}', { number: index + 1 }) : t('Time')}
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
                      aria-label={t('Remove time {number}', { number: index + 1 })}
                      onClick={() =>
                        setDraft({ ...form, times: times.filter((_, i) => i !== index) })
                      }
                    >
                      {t('Remove')}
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
                {t('Add time')}
              </button>
            )}
            <div className="schedule-actions">
              <button
                disabled={frequency === 'weekly' && !weekdays.length}
                aria-busy={save.isPending || undefined}
              >
                {save.isPending ? t('Saving…') : t('Save schedule')}
              </button>
              {save.error && (
                <span className="error" role="alert">
                  <ApiErrorText message={save.error.message} />
                </span>
              )}
              {save.isSuccess && <SavedNotice>{t('Schedule saved.')}</SavedNotice>}
            </div>
          </fieldset>
        </form>
      )}
    </section>
  );
}
