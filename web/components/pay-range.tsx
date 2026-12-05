import type { SearchPreferencesData } from '../lib/types';

const currencyNames = new Intl.DisplayNames(['en'], { type: 'currency' });
const currencies = Intl.supportedValuesOf('currency');
const DEFAULT_MAXIMUM = 100_000;
const PAY_LIMIT = 400_000;

export function PayRange({
  criteria,
  onChange,
  saving,
}: {
  criteria: SearchPreferencesData;
  onChange: (value: SearchPreferencesData) => void;
  saving: boolean;
}) {
  const divisor = criteria.pay_period === 'monthly' ? 12 : 1;
  const minimum = criteria.salary_minimum ?? 0;
  const maximum = Math.max(criteria.salary_target ?? DEFAULT_MAXIMUM, minimum);
  const exceedsLimit = maximum > PAY_LIMIT;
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
      </div>
      {exceedsLimit ? (
        <>
          <p>
            Saved minimum pay is{' '}
            {criteria.salary_minimum ? money(criteria.salary_minimum) : 'not set'}. Saved maximum
            pay is {criteria.salary_target ? money(criteria.salary_target) : 'not set'}.
          </p>
          <p className="field-help">
            This range exceeds the {money(PAY_LIMIT)} slider limit. Reset the pay range to edit it.
          </p>
        </>
      ) : (
        <>
          <label className="pay-slider">
            <span>
              Minimum pay <span className="pay-range-limit">{money(minimum)}</span>
            </span>
            <input
              type="range"
              disabled={saving}
              aria-label="Adjust minimum pay"
              aria-valuetext={money(minimum)}
              min={0}
              max={PAY_LIMIT}
              value={minimum}
              onChange={(event) =>
                onChange({
                  ...criteria,
                  salary_minimum: Math.min(event.target.valueAsNumber, maximum) || null,
                })
              }
            />
          </label>
          <label className="pay-slider">
            <span>
              Maximum pay <span className="pay-range-limit">{money(maximum)}</span>
            </span>
            <input
              type="range"
              disabled={saving}
              aria-label="Adjust maximum pay"
              aria-valuetext={money(maximum)}
              min={1}
              max={PAY_LIMIT}
              value={maximum}
              onChange={(event) =>
                onChange({
                  ...criteria,
                  salary_target: Math.max(minimum, event.target.valueAsNumber),
                })
              }
            />
          </label>
          <div className="pay-range-footer">
            <span className="pay-range-limit">{money(0)}</span>
            <span className="pay-range-limit">{money(PAY_LIMIT)}</span>
          </div>
        </>
      )}
      <p className="field-help">
        Pay preferences are optional. Choose a currency to compare published pay. Rolewatch screens
        out jobs when the highest comparable base pay falls below your minimum. Adjust the maximum
        to set a ranking target. Higher-paying jobs and jobs with missing or unclear pay can still
        appear.
      </p>
      {(criteria.salary_minimum || criteria.salary_target) && (
        <button
          className="quiet"
          type="button"
          disabled={saving}
          data-pending-action={saving || undefined}
          onClick={() => onChange({ ...criteria, salary_minimum: null, salary_target: null })}
        >
          Reset pay range
        </button>
      )}
    </section>
  );
}
