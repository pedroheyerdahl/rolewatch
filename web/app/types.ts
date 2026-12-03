export type JobFit = {
  role: 'target' | 'other' | 'unclear';
  requirements: 'met' | 'gaps' | 'unknown' | 'conflict';
  location: 'eligible' | 'excluded' | 'unknown';
  pay:
    | 'at_or_above_minimum'
    | 'at_or_above_target'
    | 'preferred_currency'
    | 'below_minimum'
    | 'unknown';
};
export type JobRow = {
  previous_assessment: boolean;
  id: string;
  title: string;
  company: string;
  url: string;
  location: string | null;
  salary: string | null;
  outcome: string;
  reason: string;
  status: string;
  fit: JobFit | null;
  closed_at_stage?: string | null;
  review_pending: boolean;
  status_changed_at: string | null;
  screened_out: boolean;
  restored: boolean;
  screening_stage: string | null;
  posted_at: string | null;
  found_at: string | null;
  next_action: string | null;
};
export type Evidence = { quote: string; fact_ids: string[]; source_url?: string };
export type Fact = { id: string; text: string };
export type JobDetail = JobRow & {
  application_event_id?: number | null;
  posting_url: string | null;
  version: string;
  description: string;
  hq_evidence: string | null;
  hq_source: string | null;
  location_source: string | null;
  has_live_source: boolean;
  has_current_assessment: boolean;
  evidence: Evidence[];
  profile_facts: Fact[];
  uncertainties: string[];
  review_question: string | null;
  restored_screening: {
    restored_from?: 'skipped';
    version: string;
    outcome: string;
    reason: string;
    evidence: Evidence[];
    screening_stage: string | null;
  } | null;
};
export type Run = {
  id: string;
  kind: 'search' | 'live';
  created_at: string;
  finished_at: string | null;
  new_versions: number;
  pending_assessments: number;
  screening_budget_deferred: number;
  screening_resumes_at: string | null;
  matches: number;
  waiting_for_review: number;
  failed_assessments: number;
  source_checks: number;
  postings: Partial<Record<'new' | 'updated' | 'reused', number>> | null;
  source_failures: {
    name: string;
    error: string | null;
    category: 'rate_limited' | 'blocked' | 'unavailable' | 'temporarily_unavailable' | 'failed';
  }[];
  current_assessment: { title: string; company: string } | null;
  phase:
    'queued' | 'collecting' | 'screening' | 'paused' | 'ready' | 'partial' | 'error' | 'cancelled';
};
export type OnboardingStatus = {
  brief_saved: boolean;
  has_evidence: boolean;
  search_completed: boolean;
  hidden: boolean;
};
export type RunSummary = {
  latest: Pick<Run, 'created_at' | 'finished_at' | 'phase'> | null;
  latest_search?: Pick<Run, 'created_at' | 'finished_at' | 'phase'> | null;
  active_run_id: string | null;
  onboarding?: OnboardingStatus;
  watching: boolean;
};
export type WorkRole = {
  id: string;
  title: string;
  company: string;
  location?: string;
  period: string;
  responsibilities: string[];
};
export type Credential = { id: string; name: string; organization: string; period: string };
export type Profile = {
  facts: Fact[];
  languages: string[];
  missing_skills?: string[];
  work_history?: WorkRole[];
  education?: Credential[];
  certifications?: Credential[];
  resume?: { filename: string };
};
export type Criteria = {
  titles: string[];
  skills: string[];
  avoid: string[];
  preferred_employers: string[];
  salary_minimum: number | null;
  salary_target: number | null;
  pay_currency: string | null;
  work_arrangements: ('remote' | 'hybrid' | 'onsite')[];
  residence: string | null;
  authorized: string[];
  employer_locations: string[];
  employment_types: string[];
  excluded_posting_languages: string[];
  exclude_local_payroll: boolean;
  pay_period: 'annual' | 'monthly';
};
export type ParsedResume = {
  filename: string;
  skills: string[];
  languages: string[];
  work_history: WorkRole[];
  education: Credential[];
  certifications: Credential[];
  work_source_quotes?: Record<string, string[]>;
  unassigned_candidates: { source: string; text: string; suggested_text?: string | null }[];
};
export type JobFacetName = 'title' | 'place' | 'status';
export type JobFacetOption = { value: string; count: number };
export type JobBrowse = { jobs: JobRow[]; total: number };
export type JobMetadata = {
  totals: Record<string, number>;
  facets: Record<JobFacetName, JobFacetOption[]>;
};
export const APPLICATION_STAGES = [
  'Submitted',
  'Recruiter screen',
  'Interviewing',
  'Technical interview',
  'Final interview',
  'Offer',
];
const CLOSED_APPLICATION_STATUSES = ['Rejected', 'Declined'] as const;
export type ClosedApplicationStatus = (typeof CLOSED_APPLICATION_STATUSES)[number];
export const STATUSES = [
  'Not applied yet',
  ...APPLICATION_STAGES,
  ...CLOSED_APPLICATION_STATUSES,
  'Decided not to apply',
];

export function isClosedApplication(status: string): status is ClosedApplicationStatus {
  return CLOSED_APPLICATION_STATUSES.some((outcome) => outcome === status);
}

export function jobStatusLabel(status: string) {
  switch (status) {
    case 'Rejected':
      return 'Rejected by employer';
    case 'Declined':
      return 'Declined by you';
    case 'Decided not to apply':
      return 'Skipped';
    default:
      return status;
  }
}

export type FeedbackEntry = {
  id: number;
  title: string;
  company: string;
  action: 'skip' | 'restore';
  source: string;
  reason: string;
  evidence: { reason?: string; evidence?: Evidence[] };
};
