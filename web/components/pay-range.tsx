import { useT, useLocale } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { useMemo, type CSSProperties } from 'react';
import type { SearchPreferencesData } from '../lib/types';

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
  const t = useT(settingsMessages);
  const locale = useLocale();
  const divisor = criteria.pay_period === 'monthly' ? 12 : 1;
  const minimum = criteria.salary_minimum ?? 0;
  const maximum = Math.max(criteria.salary_target ?? DEFAULT_MAXIMUM, minimum);
  const exceedsLimit = maximum > PAY_LIMIT;
  const rangeLimit = Math.floor(PAY_LIMIT / divisor);
  const minimumValue = Math.round(minimum / divisor);
  const maximumValue = Math.round(maximum / divisor);
  const start = minimumValue / rangeLimit;
  const end = maximumValue / rangeLimit;
  // Keep saved amounts between monthly steps in range until the user moves a handle.
  const minimumCeiling = Math.max(minimumValue, Math.floor(maximum / divisor));
  const maximumFloor = Math.min(maximumValue, Math.max(1, Math.ceil(minimum / divisor)));
  const currency = criteria.pay_currency;
  const currencyNames = useMemo(
    () => new Intl.DisplayNames([locale], { type: 'currency' }),
    [locale],
  );
  const currencyOptions = useMemo(() => {
    const available =
      currency && !currencies.includes(currency) ? [...currencies, currency].sort() : currencies;
    return available.map((code) => (
      <option key={code} value={code}>
        {code} — {currencyNames.of(code)}
      </option>
    ));
  }, [currency, currencyNames]);
  const moneyFormat = new Intl.NumberFormat(locale, {
    ...(currency && { style: 'currency', currency }),
    maximumFractionDigits: 0,
  });
  const money = (amount: number) => {
    const formatted = moneyFormat.format(amount / divisor);
    return amount % divisor === 0 ? formatted : t('About {amount}', { amount: formatted });
  };
  const minimumLabel = money(minimum);
  const maximumLabel = money(maximum);
  const limitLabel = money(rangeLimit * divisor);

  function changePay(field: 'salary_minimum' | 'salary_target', current: number, next: number) {
    if (next !== current) {
      onChange({ ...criteria, [field]: next * divisor || null });
    }
  }

  return (
    <section className="preferences-group">
      <h3>{t('Pay preferences')}</h3>
      <div className="preferences-pay">
        <label>
          {t('Pay currency')}
          <select
            value={currency ?? ''}
            disabled={saving}
            onChange={(event) =>
              onChange({ ...criteria, pay_currency: event.target.value || null })
            }
          >
            <option value="">{t('No currency preference')}</option>
            {currencyOptions}
          </select>
        </label>
        <label>
          {t('Pay period')}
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
            <option value="annual">{t('Per year')}</option>
            <option value="monthly">{t('Per month')}</option>
          </select>
        </label>
      </div>
      {exceedsLimit ? (
        <>
          <p>
            {t('Saved minimum pay is {minimum}. Saved maximum pay is {maximum}.', {
              minimum: criteria.salary_minimum ? money(criteria.salary_minimum) : t('not set'),
              maximum: criteria.salary_target ? money(criteria.salary_target) : t('not set'),
            })}
          </p>
          <p className="field-help">
            {t('This range exceeds the {limit} slider limit. Reset the pay range to edit it.', {
              limit: limitLabel,
            })}
          </p>
        </>
      ) : (
        <>
          <div className="pay-range-labels">
            <span>
              {t('Minimum pay')}
              <span className="pay-range-limit">{minimumLabel}</span>
            </span>
            <span>
              {t('Maximum pay')}
              <span className="pay-range-limit">{maximumLabel}</span>
            </span>
          </div>
          <div
            className="pay-slider"
            style={
              {
                '--pay-start': `${start * 100}%`,
                '--pay-end': `${end * 100}%`,
                '--pay-midpoint': (start + end) / 2,
              } as CSSProperties
            }
          >
            <input
              type="range"
              disabled={saving}
              aria-label={t('Adjust minimum pay')}
              aria-valuetext={minimumLabel}
              aria-valuemax={minimumCeiling}
              min={0}
              max={rangeLimit}
              value={minimumValue}
              onChange={(event) =>
                changePay(
                  'salary_minimum',
                  minimumValue,
                  Math.min(event.target.valueAsNumber, minimumCeiling),
                )
              }
            />
            <input
              type="range"
              disabled={saving}
              aria-label={t('Adjust maximum pay')}
              aria-valuetext={maximumLabel}
              aria-valuemin={maximumFloor}
              min={0}
              max={rangeLimit}
              value={maximumValue}
              onChange={(event) =>
                changePay(
                  'salary_target',
                  maximumValue,
                  Math.max(event.target.valueAsNumber, maximumFloor),
                )
              }
            />
          </div>
          <div className="pay-range-footer">
            <span className="pay-range-limit">{money(0)}</span>
            <span className="pay-range-limit">{limitLabel}</span>
          </div>
        </>
      )}
      <p className="field-help">
        {t(
          'Pay preferences are optional. Choose a currency to compare published pay. Rolewatch screens out jobs when the highest comparable base pay falls below your minimum. Adjust the maximum to set a ranking target. Higher-paying jobs and jobs with missing or unclear pay can still appear.',
        )}
      </p>
      {(criteria.salary_minimum || criteria.salary_target) && (
        <button
          className="quiet"
          type="button"
          disabled={saving}
          data-pending-action={saving || undefined}
          onClick={() => onChange({ ...criteria, salary_minimum: null, salary_target: null })}
        >
          {t('Reset pay range')}
        </button>
      )}
    </section>
  );
}
