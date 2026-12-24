import type { MessageValues } from './locale';

export const skipReasons = {
  'country-restriction': "Can't work from my country",
  'not-remote': 'Job is not remote',
  'location-error': 'Listed job location is incorrect',
  'employer-location-mismatch': 'Employer outside preferred locations',
  'below-minimum': 'Pay below my minimum',
  'work-mismatch': "Job duties aren't a fit",
  'target-level-mismatch': 'Seniority mismatch',
  'missing-skills': "I'm missing required skills",
  'possible-duplicate': 'Possible duplicate',
  'job-closed': 'Job is closed or no longer available',
};

export const restoreReasons = {
  eligible: 'I can work from my location',
  'pay-acceptable': 'The compensation works for me',
  'work-relevant': 'The work is relevant to me',
  'skills-sufficient': 'My experience is a good fit',
  'want-to-consider': "I'd like to consider this role",
  'changed-mind': 'I changed my mind',
};

const reasonLabels: Record<string, string> = {
  ...skipReasons,
  ...restoreReasons,
  'local-employer': 'Employer is in my country',
};

/** Why screening hid a job, by the setting or rule that decided it. */
const screenOutReasons = {
  blocked_employers: 'The employer is on your list of blocked employers.',
  excluded_posting_languages: 'The posting is primarily in a language you chose to exclude.',
  employment_types: 'The opening rules out your selected employment types.',
  target_levels: 'The opening is for a lower level than the ones you chose.',
  salary_minimum: 'The published comparable annual maximum is below your minimum.',
  work_arrangements: 'The posting rules out your selected work arrangements.',
  residence: 'The posting rules out work from your country of residence.',
  authorized: 'The opening hires only in countries where you are not authorized to work.',
  exclude_local_payroll: 'The opening requires local payroll in your country of residence.',
  employer_locations: 'The employer is based outside your selected headquarters locations.',
  skills: 'The primary responsibility is outside the work your search targets.',
  preference: 'The role is too far from the kind of job your search describes.',
  avoid_required_duties: 'The opening requires a duty you chose to rule out: {duty}.',
  languages: 'The opening requires a language proficiency your profile rules out.',
  qualification: 'A mandatory qualification conflicts with your saved experience.',
  unplaced: 'Rolewatch could not read where this job is worked, so it is held out of your inbox.',
  location: 'The location did not match your search preferences.',
} as const;
type ScreenOutCode = keyof typeof screenOutReasons;

/**
 * The reason a job was screened out, in the reader's language. A job with no code, or one this client does not know
 * yet, keeps the reason the screening saved.
 */
export function screenOutReason(
  job: { screening_criterion: string | null; avoided_duty: string | null; reason: string },
  t: (english: (typeof screenOutReasons)[ScreenOutCode], values?: MessageValues) => string,
) {
  const code = job.screening_criterion;
  if (!code || !Object.hasOwn(screenOutReasons, code)) return job.reason;
  if (code === 'avoid_required_duties' && !job.avoided_duty) return job.reason;
  return t(screenOutReasons[code as ScreenOutCode], { duty: job.avoided_duty ?? '' });
}

export function screeningReasonLabel(reason: string) {
  return Object.hasOwn(reasonLabels, reason) ? reasonLabels[reason] : reason;
}
