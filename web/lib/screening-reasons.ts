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

export function screeningReasonLabel(reason: string) {
  return Object.hasOwn(reasonLabels, reason) ? reasonLabels[reason] : reason;
}
