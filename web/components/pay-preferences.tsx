import { useId, useMemo, useState } from 'react';
import { settingsMessages } from '../lib/settings-messages';
import type { SearchPreferencesData } from '../lib/types';
import { useLocale, useT } from './locale-provider';
import { WorkspaceSelect } from './workspace-select';

const currencies = Intl.supportedValuesOf('currency');
const wholePay = /^(?:\d+|\d{1,3}(?:,\d{3})+)$/;
const defaultAnnualSliderLimit = 400_000;

type PayFields = Pick<SearchPreferencesData, 'salary_minimum' | 'pay_currency' | 'pay_period'>;

export function PayPreferences<Criteria extends PayFields>({
  criteria,
  onChange,
  saving,
}: {
  criteria: Criteria;
  onChange: (value: Criteria) => void;
  saving: boolean;
}) {
  const t = useT(settingsMessages);
  const locale = useLocale();
  const minimumError = t('Enter a whole amount such as 185000 or 185,000.');
  const divisor = criteria.pay_period === 'monthly' ? 12 : 1;
  const minimum = criteria.salary_minimum;
  const inputLimit = Math.floor(Number.MAX_SAFE_INTEGER / divisor);
  const displayedMinimum = Math.min(inputLimit, Math.round((minimum ?? 0) / divisor));
  const [annualSliderLimit, setAnnualSliderLimit] = useState(defaultAnnualSliderLimit);
  const annualLimit = Math.max(annualSliderLimit, minimum ?? 0);
  const sliderStep = divisor === 12 ? 500 : 5_000;
  const sliderLimit = Math.min(
    inputLimit,
    Math.ceil(annualLimit / divisor / sliderStep) * sliderStep,
  );
  const minimumHelp = useId();
  const [minimumDraft, setMinimumDraft] = useState<{ text: string; invalid: boolean } | null>(null);
  const invalidMinimum = minimumDraft?.invalid ?? false;
  const currency = criteria.pay_currency;
  const money = new Intl.NumberFormat(locale, {
    ...(currency ? { style: 'currency' as const, currency } : {}),
    maximumFractionDigits: 0,
  });
  const noCurrencyPreference = t('No currency preference');
  const currencyOptions = useMemo(() => {
    const currencyNames = new Intl.DisplayNames([locale], { type: 'currency' });
    const available =
      currency && !currencies.includes(currency) ? [...currencies, currency].sort() : currencies;
    return [
      { value: '', label: noCurrencyPreference },
      ...available.map((code) => ({ value: code, label: `${code} — ${currencyNames.of(code)}` })),
    ];
  }, [currency, locale, noCurrencyPreference]);

  function changeMinimum(input: string, next = criteria) {
    const text = input.trim();
    const amount = next.pay_currency === 'USD' ? text.replace(/^\$\s*/, '') : text;
    const annual = Number(amount.replaceAll(',', '')) * divisor;
    const valid = (!text || wholePay.test(amount)) && Number.isSafeInteger(annual);
    setMinimumDraft({ text: input, invalid: !valid });
    if (valid) {
      if (!annual) setAnnualSliderLimit(defaultAnnualSliderLimit);
      onChange({ ...next, salary_minimum: annual || null });
    } else if (next !== criteria) onChange(next);
  }

  function changePayUnit(next: Criteria) {
    if (next.pay_currency !== currency) setAnnualSliderLimit(defaultAnnualSliderLimit);
    if (minimumDraft?.invalid && next.pay_currency !== currency) {
      changeMinimum(minimumDraft.text, next);
      return;
    }
    if (!invalidMinimum) setMinimumDraft(null);
    onChange(next);
  }

  return (
    <section id="pay" className="preferences-group">
      <h3>{t('Pay preferences')}</h3>
      <div className="preferences-pay">
        <WorkspaceSelect
          label={t('Pay currency')}
          value={currency ?? ''}
          disabled={saving}
          onChange={(value) => changePayUnit({ ...criteria, pay_currency: value || null })}
          options={currencyOptions}
        />
        <WorkspaceSelect<PayFields['pay_period']>
          label={t('Pay period')}
          value={criteria.pay_period}
          disabled={saving}
          onChange={(value) => changePayUnit({ ...criteria, pay_period: value })}
          options={[
            { value: 'annual', label: t('Per year') },
            { value: 'monthly', label: t('Per month') },
          ]}
        />
        <label>
          {t('Minimum pay')}
          <input
            type="text"
            inputMode="numeric"
            ref={(input) => input?.setCustomValidity(invalidMinimum ? minimumError : '')}
            placeholder={t('No minimum')}
            aria-invalid={invalidMinimum || undefined}
            aria-describedby={invalidMinimum ? `${minimumHelp}-error` : minimumHelp}
            value={minimumDraft?.text ?? (minimum === null ? '' : displayedMinimum)}
            disabled={saving}
            onBlur={() => {
              if (!invalidMinimum) setMinimumDraft(null);
            }}
            onChange={(event) => changeMinimum(event.currentTarget.value)}
          />
        </label>
      </div>
      <div className="preferences-pay-slider">
        <input
          type="range"
          min={0}
          max={sliderLimit}
          step={sliderStep}
          value={minimum ? Math.max(sliderStep, displayedMinimum) : 0}
          disabled={saving}
          aria-label={t('Adjust minimum pay')}
          aria-valuetext={minimum ? money.format(displayedMinimum) : t('No minimum')}
          onChange={(event) => {
            const annual = event.currentTarget.valueAsNumber * divisor;
            // Keep the scale steady while moving down from a larger exact amount.
            setAnnualSliderLimit(annual ? annualLimit : defaultAnnualSliderLimit);
            setMinimumDraft(null);
            onChange({ ...criteria, salary_minimum: annual || null });
          }}
        />
        <div className="preferences-pay-scale" aria-hidden="true">
          <span>{t('No minimum')}</span>
          <span>{money.format(sliderLimit)}</span>
        </div>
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
