'use client';

import { useState, type AnimationEvent, type CSSProperties } from 'react';
import { useT } from '../../../components/locale-provider';
import { publicMessages } from '../public-messages';

// Each layout keeps all labels readable when shown together in reduced motion.
// A position is the bearing in degrees, distance from the center in percent, and label side.
const radarOpenings = [
  {
    role: 'Operations Manager',
    company: 'Harbor Supply',
    positions: [
      [257, 65, 'right'],
      [244, 73, 'right'],
      [231, 65, 'left'],
    ],
  },
  {
    role: 'Product Designer',
    company: 'Maple Studio',
    positions: [
      [239, 65, 'right'],
      [254, 50, 'right'],
      [196, 88, 'left'],
    ],
  },
  {
    role: 'Backend Engineer',
    company: 'Northline Systems',
    positions: [
      [216, 60, 'left'],
      [226, 70, 'right'],
      [244, 61, 'right'],
    ],
  },
  {
    role: 'Customer Support Specialist',
    company: 'Cedar Labs',
    positions: [
      [210, 76, 'left'],
      [193, 85, 'left'],
      [218, 78, 'left'],
    ],
  },
  {
    role: 'Data Analyst',
    company: 'Juniper Works',
    positions: [
      [195, 86, 'left'],
      [215, 78, 'left'],
      [257, 46, 'right'],
    ],
  },
  {
    role: 'Marketing Manager',
    company: 'Fieldwork Studio',
    positions: [
      [246, 67, 'left'],
      [250, 65, 'left'],
      [227, 67, 'right'],
    ],
  },
  {
    role: 'Recruiter',
    company: 'Alder Group',
    positions: [
      [184, 62, 'left'],
      [188, 66, 'left'],
      [189, 66, 'left'],
    ],
  },
] as const;

const layoutCount = radarOpenings[0].positions.length;

export function SignInRadar({ initialLayoutSeed }: { initialLayoutSeed: number }) {
  const t = useT(publicMessages);
  const [layout, setLayout] = useState(() => initialLayoutSeed % layoutCount);

  function chooseNextLayout(event: AnimationEvent) {
    if (event.animationName !== 'sign-in-radar-sweep') return;

    const offset = 1 + Math.floor(Math.random() * (layoutCount - 1));
    setLayout((current) => (current + offset) % layoutCount);
  }

  return (
    <aside className="sign-in-preview" aria-labelledby="search-preview-title">
      <div className="sign-in-preview-content">
        <h2 id="search-preview-title">
          {t('Don’t let your next job fly')} <span>{t('under the radar.')}</span>
        </h2>
        <p>{t('Discover openings beyond your usual job boards.')}</p>
      </div>
      <div className="sign-in-radar-space">
        <div className="sign-in-radar">
          <div className="sign-in-radar-face" aria-hidden="true">
            <span className="sign-in-radar-sweep" onAnimationIteration={chooseNextLayout} />
          </div>
          <ul role="list" aria-label={t('Sample job openings')} className="sign-in-radar-openings">
            {radarOpenings.map(({ role, company, positions }) => {
              const [bearing, distance, labelSide] = positions[layout];
              return (
                <li
                  key={role}
                  data-label-side={labelSide}
                  style={{ '--bearing': bearing, '--distance': `${distance}%` } as CSSProperties}
                >
                  <span className="sign-in-radar-blip" aria-hidden="true" />
                  <div className="sign-in-radar-tag">
                    <strong>{t(role)}</strong>
                    <span>{company}</span>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      </div>
    </aside>
  );
}
