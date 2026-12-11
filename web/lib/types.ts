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
  unread_cause: 'not_run' | 'deferred' | 'read_failed' | 'no_reader' | null;
  disagreement: boolean;
};
export type ScreeningBudgetReason =
  | 'account_screening'
  | 'account_monthly'
  | 'account_openai'
  | 'shared_openai'
  | 'run_rechecks'
  | 'unknown';
type BillingIssue = 'exa_billing' | 'openai_billing';

export type Run = {
  id: string;
  inbox_revision?: string;
  kind: 'search' | 'live' | 'rescreen';
  error?: string | null;
  created_at: string;
  finished_at: string | null;
  new_versions: number;
  pending_assessments: number;
  screening_budget_deferred: number;
  screening_resumes_at: string | null;
  screening_budget_reasons?: ScreeningBudgetReason[];
  blocks_search: boolean;
  screening_daily_call_limit?: number;
  screening_billing_blocked?: boolean;
  matches: number;
  waiting_for_review: number;
  source_checks: number;
  postings: Partial<Record<'new' | 'updated' | 'reused', number>> | null;
  source_failures: {
    name: string;
    error: string | null;
    stage?: 'screening';
    category:
      | 'rate_limited'
      | 'account_monthly'
      | 'blocked'
      | 'unavailable'
      | 'temporarily_unavailable'
      | 'failed'
      | 'model_refusal'
      | 'application_facts_unavailable'
      | 'description_facts_unavailable'
      | 'research_facts_unavailable'
      | 'employer_research_unavailable'
      | BillingIssue
      | ScreeningBudgetReason;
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
  latest_search?: Pick<Run, 'created_at' | 'finished_at' | 'phase'> | null;
  search_in_progress?: boolean;
  full_search_completed?: boolean;
  search_running?: boolean;
  active_run_id: string | null;
  multiple_cancel_targets?: boolean;
  onboarding?: OnboardingStatus;
  screening_billing_blocked?: boolean;
  watching: boolean;
  polling: boolean;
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
export type SearchPreferencesData = {
  titles: string[];
  skills: string[];
  avoid: string[];
  avoid_required_duties: string[];
  target_levels: RoleLevel[];
  preferred_employers: string[];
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
