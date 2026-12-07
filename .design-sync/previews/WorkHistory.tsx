import { useState } from 'react';
import { WorkHistory } from 'rolewatch-web';

const roles: Parameters<typeof WorkHistory>[0]['roles'] = [
  {
    id: 'r1',
    title: 'Senior Product Designer',
    company: 'Northwind Health',
    location: 'Remote · São Paulo, Brazil',
    period: 'Mar 2022 – present',
    responsibilities: [
      'Led the redesign of patient onboarding, lifting completion from 61% to 78%.',
      'Built and maintained the shared design system used by four product teams.',
    ],
  },
  {
    id: 'r2',
    title: 'Product Designer',
    company: 'Lumen Freight',
    location: 'Lisbon, Portugal',
    period: 'Jun 2019 – Feb 2022',
    responsibilities: ['Designed dispatcher tools for real-time shipment tracking.'],
  },
];

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <section className="page-section profile-page" style={{ maxWidth: 720 }}>
      <form className="profile-editor-form">
        <fieldset className="form-controls">{children}</fieldset>
      </form>
    </section>
  );
}

export function Collapsed() {
  const [value, setValue] = useState(roles);
  return (
    <Frame>
      <WorkHistory roles={value} onChange={setValue} />
    </Frame>
  );
}

export function ExpandedWithResumeWording() {
  const [value, setValue] = useState(roles.slice(0, 1));
  return (
    <Frame>
      <div ref={(node) => node?.querySelector('details')?.setAttribute('open', '')}>
        <WorkHistory
          roles={value}
          onChange={setValue}
          sourceQuotes={{
            r1: [
              'Owned end-to-end redesign of onboarding flow (+17pp completion)',
              'Created and evangelized the Northwind design system across 4 squads',
            ],
          }}
        />
      </div>
    </Frame>
  );
}

export function Empty() {
  const [value, setValue] = useState<typeof roles>([]);
  return (
    <Frame>
      <WorkHistory roles={value} onChange={setValue} />
    </Frame>
  );
}
