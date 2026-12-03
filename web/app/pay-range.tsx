import type { CSSProperties } from 'react';
import type { Criteria } from './types';

export function PayRange({ criteria, onChange, compact }: {
  criteria: Criteria; onChange: (value: Criteria) => void; compact?: boolean;
}) {
  const monthly = criteria.pay_period === 'monthly';
  const divisor = monthly ? 12 : 1;
  const minimum = criteria.salary_minimum === null ? '' : Number((criteria.salary_minimum / divisor).toFixed(2));
  const target = criteria.salary_target === null ? '' : Number((criteria.salary_target / divisor).toFixed(2));
  const bucket = monthly ? 5_000 : 60_000;
  const maximum = Math.max(bucket * 6, Math.ceil(Math.max(minimum || 0, target || 0) / bucket) * bucket);
  const rangeFill = {
    '--pay-start': `${(minimum || 0) / maximum * 100}%`,
    '--pay-end': `${Math.max(minimum || 0, target || 0) / maximum * 100}%`,
  } as CSSProperties;
  const update = (key: 'salary_minimum' | 'salary_target', value: string | number) =>
    onChange({ ...criteria, [key]: value === '' ? null : Math.round(Number(value) * divisor) });
  const money = (value: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(value);

  return <section className="criteria-group">
    <h3>{compact ? 'Minimum pay' : 'Pay range'}</h3>
    <div className="criteria-pay">
      <label>Pay period
        <select className="control-picker" value={criteria.pay_period}
          onChange={event => onChange({ ...criteria, pay_period: event.target.value as Criteria['pay_period'] })}>
          <option value="annual">Per year</option><option value="monthly">Per month</option>
        </select>
      </label>
      <label>Minimum · USD<input type="number" min={1 / divisor} max={10_000_000 / divisor} step="any" required
        value={minimum} onChange={event => update('salary_minimum', event.target.value)} /></label>
      {(!compact || target !== '') && <label>Target · USD (optional)<input type="number" min={minimum || 1 / divisor} max={10_000_000 / divisor} step="any"
        value={target} onChange={event => update('salary_target', event.target.value)} /></label>}
    </div>
    {!compact && <div className="pay-range" role="group" aria-label="Adjust pay range" style={rangeFill}>
      <input type="range" aria-label="Adjust minimum pay" aria-valuetext={minimum === '' ? 'Unset' : money(minimum)}
        min={0} max={maximum} step={monthly ? 100 : 1000} value={minimum || 0}
        onChange={event => update('salary_minimum', Math.max(1, Math.min(target || maximum, Number(event.target.value))))} />
      <input type="range" aria-label="Adjust target pay" aria-valuetext={target === '' ? 'Unset' : money(target)}
        min={0} max={maximum} step={monthly ? 100 : 1000} value={target || 0}
        onChange={event => update('salary_target', Math.min(10_000_000 / divisor, Math.max(minimum || 1, Number(event.target.value))))} />
    </div>}
    <p className="field-help">Rolewatch screens out jobs on pay if the highest published base pay that applies to you is below your minimum. Jobs with missing or unclear pay can still appear in your inbox.</p>
  </section>;
}
