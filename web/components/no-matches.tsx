import Link from 'next/link';
import { jobMessages } from '../lib/job-messages';
import type { ScreenOuts } from '../lib/types';
import { useLocale, useT } from './locale-provider';

const PREFERENCES = '/settings/search-preferences';
type Fix = { reason: keyof typeof jobMessages; action: keyof typeof jobMessages; href: string };
const OFF_TARGET: Fix = {
  reason:
    'Most jobs center on work outside what you target ({count} of {total}). Add the titles and work you’d also consider.',
  action: 'Edit search targets',
  href: `${PREFERENCES}#search-targets`,
};
// For each setting screening can exclude on: why most jobs failed it, and where the user can change it.
const FIXES: Record<string, Fix> = {
  authorized: {
    reason:
      'Most jobs hire only in countries where you aren’t authorized to work ({count} of {total}). Add more countries if you’re authorized to work in them.',
    action: 'Edit countries',
    href: `${PREFERENCES}#where-you-can-work`,
  },
  residence: {
    reason:
      'Most jobs rule out working from your country of residence ({count} of {total}). Check where you can work.',
    action: 'Edit countries',
    href: `${PREFERENCES}#where-you-can-work`,
  },
  work_arrangements: {
    reason:
      'Most jobs don’t offer the work arrangements you chose ({count} of {total}). Add hybrid or on-site if they work for you.',
    action: 'Edit work arrangements',
    href: `${PREFERENCES}#where-you-can-work`,
  },
  exclude_local_payroll: {
    reason:
      'Most jobs require local payroll in your country ({count} of {total}). Allow local payroll if you can accept it.',
    action: 'Edit payroll setting',
    href: `${PREFERENCES}#employment`,
  },
  employer_locations: {
    reason:
      'Most employers are based outside the headquarters locations you chose ({count} of {total}). Add more locations if you’re open to them.',
    action: 'Edit headquarters',
    href: `${PREFERENCES}#employer-headquarters`,
  },
  target_levels: {
    reason:
      'Most jobs are below the seniority levels you chose ({count} of {total}). Add a lower level if you’re open to it.',
    action: 'Edit seniority levels',
    href: `${PREFERENCES}#search-targets`,
  },
  salary_minimum: {
    reason:
      'Most jobs publish pay below your minimum ({count} of {total}). Lower your minimum if you’re flexible.',
    action: 'Edit minimum pay',
    href: `${PREFERENCES}#pay`,
  },
  employment_types: {
    reason:
      'Most jobs offer a different employment type ({count} of {total}). Add more employment types if they work for you.',
    action: 'Edit employment types',
    href: `${PREFERENCES}#employment`,
  },
  excluded_posting_languages: {
    reason:
      'Most postings are written in a language you excluded ({count} of {total}). Remove languages you can read.',
    action: 'Edit languages',
    href: `${PREFERENCES}#employment`,
  },
  skills: OFF_TARGET,
  preference: OFF_TARGET,
  avoid_required_duties: {
    reason:
      'Most jobs require a duty you ruled out ({count} of {total}). Remove duties you could accept.',
    action: 'Edit search targets',
    href: `${PREFERENCES}#search-targets`,
  },
  languages: {
    reason:
      'Most jobs require a language your profile rules out ({count} of {total}). Add the languages you speak to your profile.',
    action: 'Edit profile',
    href: '/settings',
  },
  qualification: {
    reason:
      'Most jobs ask for a qualification your saved experience conflicts with ({count} of {total}). Check the experience in your profile.',
    action: 'Edit profile',
    href: '/settings',
  },
};

/** The inbox before any job has matched: what matching checked, and the one change most likely to let jobs through. */
export function NoMatches({ screenOuts }: { screenOuts: ScreenOuts }) {
  const t = useT(jobMessages);
  const number = new Intl.NumberFormat(useLocale());
  const { checked, criterion, screened_out: count } = screenOuts;
  const fix = criterion && count ? FIXES[criterion] : undefined;
  return (
    <section className="panel no-matches" aria-labelledby="no-matches-title">
      <h2 id="no-matches-title">{t('No matches yet')}</h2>
      <p>
        {t(
          'Rolewatch checked the {count} open jobs that best fit your preferences and none passed. It checks new jobs every day.',
          { count: number.format(checked) },
        )}
      </p>
      {fix && (
        <p className="no-matches-fix">
          {t(fix.reason, { count: number.format(count), total: number.format(checked) })}
        </p>
      )}
      <div className="no-matches-actions">
        {fix && (
          <Link className="button-link" href={fix.href}>
            {t(fix.action)}
          </Link>
        )}
        <Link href="/screened-out">{t('See screened-out jobs')}</Link>
      </div>
    </section>
  );
}
