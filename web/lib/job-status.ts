import type { JobRow } from './types';

export const NOT_APPLIED = 'Not applied yet';
export const SKIPPED = 'Decided not to apply';
export const SUBMITTED = 'Submitted';
export const ASSESSMENT_UNAVAILABLE = 'Assessment unavailable';
export const APPLICATION_STAGES = [
  SUBMITTED,
  'Recruiter screen',
  'Interviewing',
  'Technical interview',
  'Final interview',
  'Offer',
] as const;
const CLOSED_APPLICATION_STATUSES = ['Rejected', 'Declined'] as const;
export type ApplicationStage = (typeof APPLICATION_STAGES)[number];
export type ClosedApplicationStatus = (typeof CLOSED_APPLICATION_STATUSES)[number];
export const STATUSES = [
  NOT_APPLIED,
  ...APPLICATION_STAGES,
  ...CLOSED_APPLICATION_STATUSES,
  SKIPPED,
] as const;
export type ApplicationStatus = (typeof STATUSES)[number];
export type JobStatus = ApplicationStatus | 'Incomplete' | 'Unknown';

export function isApplicationStage(status: string): status is ApplicationStage {
  return APPLICATION_STAGES.some((stage) => stage === status);
}

export function isClosedApplication(status: string): status is ClosedApplicationStatus {
  return CLOSED_APPLICATION_STATUSES.some((outcome) => outcome === status);
}

export function jobStatusLabel(status: string) {
  switch (status) {
    case 'Rejected':
      return 'Rejected by employer';
    case 'Declined':
      return 'Declined by you';
    case SKIPPED:
      return 'Skipped';
    default:
      return status;
  }
}

export function jobNextAction(job: Pick<JobRow, 'status' | 'next_action'>) {
  return job.status === NOT_APPLIED || isClosedApplication(job.status) ? null : job.next_action;
}
