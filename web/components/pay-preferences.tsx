import { useId, useMemo, useState } from 'react';
import { settingsMessages } from '../lib/settings-messages';
import type { SearchPreferencesData } from '../lib/types';
import { useLocale, useT } from './locale-provider';

const currencies = Intl.supportedValuesOf('currency');
const wholePay = /^(?:\d+|\d{1,3}(?:,\d{3})+)$/;

export function PayPreferences({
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
  const minimumError = t('Enter a whole amount such as 185000 or 185,000.');
  const divisor = criteria.pay_period === 'monthly' ? 12 : 1;
  const minimum = criteria.salary_minimum;
  const inputLimit = Math.floor(Number.MAX_SAFE_INTEGER / divisor);
  const minimumHelp = useId();
  const [minimumDraft, setMinimumDraft] = useState<{ text: string; invalid: boolean } | null>(null);
  const invalidMinimum = minimumDraft?.invalid ?? false;
  const currency = criteria.pay_currency;
  const currencyOptions = useMemo(() => {
    const currencyNames = new Intl.DisplayNames([locale], { type: 'currency' });
    const available =
      currency && !currencies.includes(currency) ? [...currencies, currency].sort() : currencies;
    return available.map((code) => (
      <option key={code} value={code}>
        {code} — {currencyNames.of(code)}
      </option>
    ));
  }, [currency, locale]);

  function changeMinimum(input: string, next = criteria) {
    const text = input.trim();
    const amount = next.pay_currency === 'USD' ? text.replace(/^\$\s*/, '') : text;
    const annual = Number(amount.replaceAll(',', '')) * divisor;
    const valid = (!text || wholePay.test(amount)) && Number.isSafeInteger(annual);
    setMinimumDraft({ text: input, invalid: !valid });
    if (valid) onChange({ ...next, salary_minimum: annual || null });
    else if (next !== criteria) onChange(next);
  }

  function changePayUnit(next: SearchPreferencesData) {
    if (minimumDraft?.invalid && next.pay_currency !== currency) {
      changeMinimum(minimumDraft.text, next);
      return;
    }
    if (!invalidMinimum) setMinimumDraft(null);
    onChange(next);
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
              changePayUnit({ ...criteria, pay_currency: event.target.value || null })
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
              changePayUnit({
                ...criteria,
                pay_period: event.target.value as SearchPreferencesData['pay_period'],
              })
            }
          >
            <option value="annual">{t('Per year')}</option>
            <option value="monthly">{t('Per month')}</option>
          </select>
        </label>
        <label>
          {t('Minimum pay')}
          <input
            type="text"
            inputMode="numeric"
            ref={(input) => input?.setCustomValidity(invalidMinimum ? minimumError : '')}
            placeholder={t('No minimum')}
            aria-invalid={invalidMinimum || undefined}
            aria-describedby={invalidMinimum ? `${minimumHelp}-error` : minimumHelp}
            value={
              minimumDraft?.text ??
              (minimum === null ? '' : Math.min(inputLimit, Math.round(minimum / divisor)))
            }
            disabled={saving}
            onBlur={() => {
              if (!invalidMinimum) setMinimumDraft(null);
            }}
            onChange={(event) => changeMinimum(event.currentTarget.value)}
          />
        </label>
      </div>
      {invalidMinimum && (
        <div className="error" id={`${minimumHelp}-error`}>
          {minimumError}
        </div>
      )}
      <p className="field-help" id={minimumHelp}>
        {t(
          'Choose a currency to compare published base pay. Jobs are screened out when the highest comparable pay falls below your minimum. Jobs with unclear pay can still appear.',
        )}
        {minimum !== null &&
          minimum % divisor !== 0 &&
          t(' The monthly amount is rounded for display.')}
      </p>
    </section>
  );
}
