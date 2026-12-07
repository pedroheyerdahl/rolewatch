import { useState } from 'react';
import { PayPreferences } from 'rolewatch-web';

const criteria = {
  titles: ['Senior Product Designer'],
  skills: ['Figma', 'Design systems'],
  avoid: [],
  target_levels: [],
  preferred_employers: [],
  salary_minimum: 150000,
  pay_currency: 'USD',
  work_arrangements: ['remote'],
  residence: 'BR',
  authorized: [],
  employer_locations: [],
  employment_types: [],
  excluded_posting_languages: [],
  exclude_local_payroll: false,
  pay_period: 'annual',
} as const;

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <section className="page-section" style={{ maxWidth: 720 }}>
      <form>{children}</form>
    </section>
  );
}

export function AnnualUSD() {
  const [value, setValue] = useState<any>(criteria);
  return (
    <Frame>
      <PayPreferences criteria={value} onChange={setValue} saving={false} />
    </Frame>
  );
}

export function MonthlyBRL() {
  const [value, setValue] = useState<any>({ ...criteria, pay_currency: 'BRL', pay_period: 'monthly', salary_minimum: 264000 });
  return (
    <Frame>
      <PayPreferences criteria={value} onChange={setValue} saving={false} />
    </Frame>
  );
}

export function NoPreference() {
  const [value, setValue] = useState<any>({ ...criteria, pay_currency: null, salary_minimum: null });
  return (
    <Frame>
      <PayPreferences criteria={value} onChange={setValue} saving={false} />
    </Frame>
  );
}

export function Saving() {
  return (
    <Frame>
      <PayPreferences criteria={{ ...criteria, pay_currency: 'EUR', salary_minimum: 95000 } as any} onChange={() => {}} saving />
    </Frame>
  );
}
