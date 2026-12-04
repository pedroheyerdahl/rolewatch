import type { CSSProperties } from 'react';
import type { SearchPreferencesData } from './types';

const currencyNames = new Intl.DisplayNames(['en'], { type: 'currency' });
const currencies = Intl.supportedValuesOf('currency');

export function PayRange({
  criteria,
  onChange,
  compact,
  saving,
}: {
  criteria: SearchPreferencesData;
  onChange: (value: SearchPreferencesData) => void;
  compact?: boolean;
  saving: boolean;
}) {
  const monthly = criteria.pay_period === 'monthly';
  const divisor = monthly ? 12 : 1;
  const minimum =
    criteria.salary_minimum === null ? '' : Number((criteria.salary_minimum / divisor).toFixed(2));
  const target =
    criteria.salary_target === null ? '' : Number((criteria.salary_target / divisor).toFixed(2));
  const bucket = monthly ? 5_000 : 60_000;
  const inputLimit = Number.MAX_SAFE_INTEGER / divisor;
  const maximum = Math.min(
    inputLimit,
    Math.max(bucket * 6, Math.ceil(Math.max(minimum || 0, target || 0) / bucket) * bucket),
  );
  const rangeFill = {
    '--pay-start': `${((minimum || 0) / maximum) * 100}%`,
    '--pay-end': `${(Math.max(minimum || 0, target || 0) / maximum) * 100}%`,
  } as CSSProperties;
  const update = (key: 'salary_minimum' | 'salary_target', value: string | number) =>
    onChange({
      ...criteria,
      [key]:
        value === ''
          ? null
          : Math.min(Number.MAX_SAFE_INTEGER, Math.round(Number(value) * divisor)),
    });
  const money = (value: number) =>
    criteria.pay_currency
      ? new Intl.NumberFormat('en-US', {
          style: 'currency',
          currency: criteria.pay_currency,
        }).format(value)
      : new Intl.NumberFormat('en-US').format(value);
  const availableCurrencies =
    criteria.pay_currency && !currencies.includes(criteria.pay_currency)
      ? [...currencies, criteria.pay_currency].sort()
      : currencies;

  return (
    <section className="preferences-group">
      <h3>Pay preferences</h3>
      <div className="preferences-pay">
        <label>
          Pay currency
          <select
            value={criteria.pay_currency ?? ''}
            disabled={saving}
            onChange={(event) =>
              onChange({ ...criteria, pay_currency: event.target.value || null })
            }
          >
            <option value="">No currency preference</option>
            {availableCurrencies.map((currency) => (
              <option key={currency} value={currency}>
                {currency} — {currencyNames.of(currency)}
              </option>
            ))}
          </select>
        </label>
        <label>
          Pay period
          <select
            className="control-picker"
            value={criteria.pay_period}
            disabled={saving}
            onChange={(event) =>
              onChange({
                ...criteria,
                pay_period: event.target.value as SearchPreferencesData['pay_period'],
              })
            }
          >
            <option value="annual">Per year</option>
            <option value="monthly">Per month</option>
          </select>
        </label>
        <label>
          Minimum pay
          <input
            type="number"
            readOnly={saving}
            min={1 / divisor}
            max={inputLimit}
            step="any"
            value={minimum}
            onChange={(event) => update('salary_minimum', event.target.value)}
          />
        </label>
        {(!compact || target !== '') && (
          <label>
            Target pay
            <input
              type="number"
              readOnly={saving}
              min={minimum || 1 / divisor}
              max={inputLimit}
              step="any"
              value={target}
              onChange={(event) => update('salary_target', event.target.value)}
            />
          </label>
        )}
      </div>
      {!compact && (
        <div className="pay-range" role="group" aria-label="Adjust pay range" style={rangeFill}>
          <input
            type="range"
            disabled={saving}
            aria-label="Adjust minimum pay"
            aria-valuetext={minimum === '' ? 'Unset' : money(minimum)}
            min={0}
            max={maximum}
            step={monthly ? 100 : 1000}
            value={minimum || 0}
            onChange={(event) =>
              update(
                'salary_minimum',
                Math.max(1, Math.min(target || maximum, Number(event.target.value))),
              )
            }
          />
          <input
            type="range"
            disabled={saving}
            aria-label="Adjust target pay"
            aria-valuetext={target === '' ? 'Unset' : money(target)}
            min={0}
            max={maximum}
            step={monthly ? 100 : 1000}
            value={target || 0}
            onChange={(event) =>
              update(
                'salary_target',
                Math.min(inputLimit, Math.max(minimum || 1, Number(event.target.value))),
              )
            }
          />
        </div>
      )}
      <p className="field-help">
        Pay preferences are optional. Choose a currency to compare published pay. Rolewatch screens
        out jobs when the highest comparable published base pay is below your minimum and uses your
        target to rank matches. Jobs with missing or unclear pay can still appear in your inbox.
      </p>
    </section>
  );
}
