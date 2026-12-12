import type { ApplicationStage, ApplicationStatus } from './job-status';

export const ROLE_LEVEL_LABELS = {
  entry: 'Entry-level',
  mid: 'Mid-level',
  senior: 'Senior',
  staff_principal: 'Staff / Principal',
} as const;

export type RoleLevel = keyof typeof ROLE_LEVEL_LABELS;

type JobFit = {
  role: 'target' | 'other' | 'unclear';
  requirements: 'met' | 'gaps' | 'unknown' | 'conflict';
  location: 'eligible' | 'excluded' | 'unknown';
  pay: 'at_or_above_minimum' | 'preferred_currency' | 'below_minimum' | 'unknown';
};
export type JobRow = {
  previous_assessment: boolean;
  id: string;
  title: string;
  company: string;
  location: string | null;
  salary: string | null;
  outcome: string;
  reason: string;
  status: ApplicationStatus;
  posting_status: 'Closed' | 'Posting closed' | null;
  skip_reason?: string | null;
  fit: JobFit | null;
  closed_at_stage: ApplicationStage | null;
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
  posting_clicked_at: string | null;
  application_prompt_dismissed: boolean;
  posting_url: string | null;
  alternate_postings?: { id: string; title: string; location: string | null }[];
  version: string;
  description: string;
  hq_evidence: string | null;
  hq_source: string | null;
  location_source: string | null;
  has_live_source: boolean;
  may_be_closed: boolean;
  /** When the posting of an application closed, where the index recorded it. */
  posting_closed_at: string | null;
  has_current_assessment: boolean;
  evidence: Evidence[];
  profile_facts: Fact[];
  uncertainties: string[];
  unknowns: Unknown[];
  review_question: string | null;
  profile_question?: { experience: string; quote: string } | null;
  role_level: { level: RoleLevel; quote: string; matches_target: boolean } | null;
  /** A skipped job that was never screened out is restored with only `restored_from`. */
  restored_screening:
    (ScreeningSnapshot & { restored_from?: 'skipped' }) | { restored_from: 'skipped' } | null;
};
type ScreeningSnapshot = {
  version: string;
  outcome: string;
  reason: string;
  evidence: Evidence[];
  screening_stage: string | null;
};
/** A setting screening could not decide, with the state of the fact it needs. */
export type Unknown = {
  criterion: string;
  fact: string;
  state: 'stated' | 'unstated' | 'unread';
  unread_cause: 'not_run' | 'deferred' | 'read_failed' | 'no_reader' | 'unplaced' | null;
  disagreement: boolean;
};
type OnboardingStatus = {
  brief_saved: boolean;
  has_evidence: boolean;
  search_completed: boolean;
  hidden: boolean;
};
export type MatchingStatus = {
  matching: boolean;
  onboarding: OnboardingStatus;
  index: {
    refreshed_at: string;
    next_refresh_after: string;
    open_jobs: number | null;
    sources: number | null;
  } | null;
  checking: {
    count: number;
    delay: 'billing' | 'limit' | 'monthly' | null;
    resumes_at: string | null;
  };
  latest_pass: {
    started_at: string;
    finished_at: string | null;
    total: number;
    checked: number;
    matches: number;
  } | null;
  /** When the last pass that was not cancelled finished, even while a newer one is still checking. */
  updated_at: string | null;
  new_since_visit: number;
  inbox_revision: string;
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
  revision?: string;
  languages: string[];
  missing_skills?: string[];
  work_history?: WorkRole[];
  education?: Credential[];
  certifications?: Credential[];
  resume?: { filename: string };
};
export type CoveredCompany = {
  /** The entry's identity: send it back to change or remove the entry. */
  key: string;
  name: string;
  state: 'covered' | 'looking' | 'not_found';
  open_jobs: number;
  inbox_jobs: number;
};
/** Whether any job ever reached the inbox, and the setting behind most screen-outs among the open jobs checked. */
export type ScreenOuts = {
  ever_matched: boolean;
  checked: number;
  criterion: string | null;
  screened_out: number;
};
export type SearchPreferencesData = {
  titles: string[];
  skills: string[];
  avoid: string[];
  avoid_required_duties: string[];
  target_levels: RoleLevel[];
  salary_minimum: number | null;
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
};
export type JobFacetName = 'title' | 'place' | 'status';
export type JobFacetOption = { value: string; count: number };
export type JobBrowse = { jobs: JobRow[]; has_more: boolean; inbox_revision: string };
export type JobCounts = Record<string, number>;
export type JobMetadata = {
  total: number;
  facets: Record<JobFacetName, JobFacetOption[]>;
};
export type FeedbackEntry = {
  id: number;
  title: string;
  company: string;
  action: 'skip' | 'restore';
  source: string;
  reason: string;
  evidence: { reason?: string; evidence?: Evidence[] };
};
