import type { Criteria } from './types';

export function PayRange({ criteria, onChange }: { criteria: Criteria; onChange: (value: Criteria) => void }) {
  const monthly = criteria.pay_period === 'monthly';
  const divisor = monthly ? 12 : 1;
  const minimum = Number((criteria.salary_minimum / divisor).toFixed(2));
  const target = Number((criteria.salary_target / divisor).toFixed(2));
  const bucket = monthly ? 5_000 : 60_000;
  const maximum = Math.max(bucket * 6, Math.ceil(Math.max(minimum, target) / bucket) * bucket);
  const update = (key: 'salary_minimum' | 'salary_target', value: number) =>
    onChange({ ...criteria, [key]: Math.round(value * divisor) });
  const money = (value: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(value);

  return <section className="criteria-group">
    <h3>Pay range</h3>
    <p>Set the lowest pay you’d consider and the amount you’re aiming for, in USD.</p>
    <div className="criteria-pay">
      <label>Pay period
        <select value={criteria.pay_period}
          onChange={event => onChange({ ...criteria, pay_period: event.target.value as Criteria['pay_period'] })}>
          <option value="annual">Per year</option><option value="monthly">Per month</option>
        </select>
      </label>
      <label>Minimum · USD<input type="number" min={1 / divisor} max={10_000_000 / divisor} step="any" required
        value={minimum} onChange={event => update('salary_minimum', Number(event.target.value))} /></label>
      <label>Target · USD<input type="number" min={minimum} max={10_000_000 / divisor} step="any" required
        value={target} onChange={event => update('salary_target', Number(event.target.value))} /></label>
    </div>
    <div className="pay-range" role="group" aria-label="Adjust pay range">
      <input type="range" aria-label="Adjust minimum pay" aria-valuetext={money(minimum)}
        min={0} max={maximum} step={monthly ? 100 : 1000} value={minimum}
        onChange={event => update('salary_minimum', Math.max(1, Math.min(target, Number(event.target.value))))} />
      <input type="range" aria-label="Adjust target pay" aria-valuetext={money(target)}
        min={0} max={maximum} step={monthly ? 100 : 1000} value={target}
        onChange={event => update('salary_target', Math.min(10_000_000 / divisor, Math.max(minimum, Number(event.target.value))))} />
    </div>
    <p className="field-help">Rolewatch screens out jobs with a comparable published maximum below your minimum.</p>
  </section>;
}
