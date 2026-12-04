import { useState } from 'react';
import type { SearchPreferencesData } from '../lib/types';

const currencyNames = new Intl.DisplayNames(['en'], { type: 'currency' });
const currencies = Intl.supportedValuesOf('currency');
const DEFAULT_SLIDER_LIMIT = 360_000;

export function PayRange({
  criteria,
  onChange,
  saving,
}: {
  criteria: SearchPreferencesData;
  onChange: (value: SearchPreferencesData) => void;
  saving: boolean;
}) {
  const [sliderLimit, setSliderLimit] = useState(DEFAULT_SLIDER_LIMIT);
  const divisor = criteria.pay_period === 'monthly' ? 12 : 1;
  const minimum = criteria.salary_minimum ?? 0;
  const target = criteria.salary_target ?? 0;
  const maximum = Math.max(minimum, target > 0 ? target : sliderLimit);
  const atSliderLimit = maximum === Number.MAX_SAFE_INTEGER;
  const displayAmount = (amount: number) => Number((amount / divisor).toFixed(2));
  const moneyFormat = new Intl.NumberFormat(
    'en-US',
    criteria.pay_currency ? { style: 'currency', currency: criteria.pay_currency } : undefined,
  );
  const money = (amount: number) => moneyFormat.format(amount / divisor);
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
            onChange={(event) => {
              setSliderLimit(DEFAULT_SLIDER_LIMIT);
              onChange({ ...criteria, pay_currency: event.target.value || null });
            }}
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
          Target pay
          <input
            type="number"
            readOnly={saving}
            min={displayAmount(minimum || 1)}
            max={Number.MAX_SAFE_INTEGER / divisor}
            step="any"
            value={target ? displayAmount(target) : ''}
            onChange={(event) => {
              const amount = Math.round(event.target.valueAsNumber * divisor);
              onChange({
                ...criteria,
                salary_target: Math.min(Number.MAX_SAFE_INTEGER, amount) || null,
              });
            }}
          />
        </label>
      </div>
      <label className="pay-minimum">
        <span>
          Minimum pay{' '}
          <span className="pay-range-limit">{minimum ? money(minimum) : 'Not set'}</span>
        </span>
        <input
          type="range"
          disabled={saving}
          aria-label="Adjust minimum pay"
          aria-valuetext={minimum ? money(minimum) : 'Unset'}
          min={0}
          max={maximum}
          step={1}
          value={minimum}
          onChange={(event) => {
            if (target <= 0) setSliderLimit(maximum);
            onChange({ ...criteria, salary_minimum: event.target.valueAsNumber || null });
          }}
        />
      </label>
      <div className="pay-range-footer">
        <span className="pay-range-limit" aria-live="polite">
          Up to {money(maximum)}
        </span>
        {target <= 0 && (
          <button
            className="quiet"
            type="button"
            disabled={saving || atSliderLimit}
            data-pending-action={(saving && !atSliderLimit) || undefined}
            onClick={() => setSliderLimit(Math.min(Number.MAX_SAFE_INTEGER, maximum * 10))}
          >
            Increase slider range
          </button>
        )}
      </div>
      <p className="field-help">
        Pay preferences are optional. Choose a currency to compare published pay. Rolewatch screens
        out jobs when the highest comparable published base pay is below your minimum and uses your
        target to rank matches. Jobs with missing or unclear pay can still appear in your inbox.
      </p>
    </section>
  );
}
