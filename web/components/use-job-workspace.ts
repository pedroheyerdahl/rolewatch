import { useSearchParams } from 'next/navigation';
import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { invalidateJobs, refreshQueries, send } from '../lib/api-client';
import type { MessageValues } from '../lib/locale';
import type { jobMessages } from '../lib/job-messages';
import {
  NOT_APPLIED,
  STATUSES,
  SUBMITTED,
  type ApplicationStage,
  type ApplicationStatus,
} from '../lib/job-status';
import { changeSearchRun, startSearch } from '../lib/run-state';
import type { JobBrowse, JobDetail, JobRow, SearchPreferencesData } from '../lib/types';
import type { CompanyAction, DecideJob, JobAction, ReviewDecision } from './selected-job';
import type { JOB_VIEWS } from './workspace-sidebar';

export type JobSelection = { viewKey: string; id: string; cardId?: string } | null;

export function selectedCardId(selection: JobSelection) {
  return selection?.cardId ?? selection?.id;
}

/** The filters in the URL and the API queries built from them. Saved links may carry retired status values. */
export function useJobFilters(queue: keyof typeof JOB_VIEWS) {
  const searchParams = useSearchParams();
  const requestedDays = searchParams.get('days');
  const days = requestedDays === '7' || requestedDays === '30' ? requestedDays : '';
  const filters = {
    title: searchParams.getAll('title'),
    place: searchParams.getAll('place'),
    status: searchParams
      .getAll('status')
      .filter(
        (value) =>
          STATUSES.some((status) => status === value) ||
          ['Needs review', 'Ready to review', 'Restored', 'Screened out', 'Closed'].includes(value),
      ),
  };
  const q = searchParams.get('q') || '';
  const sort = searchParams.get('sort') === 'newest' ? 'newest' : 'recommended';
  const requestedPay = searchParams.get('pay');
  const pay = requestedPay === 'published' || requestedPay === 'undisclosed' ? requestedPay : '';
  const eligibility = searchParams.get('eligibility') || '';
  const query = new URLSearchParams({ queue });
  if (eligibility) query.set('eligibility', eligibility);
  if (q) query.set('q', q);
  if (pay) query.set('pay', pay);
  if (days) query.set('days', days);
  for (const [name, values] of Object.entries(filters)) {
    values.forEach((value) => query.append(name, value));
  }
  const filtersQuery = query.toString();
  return {
    searchParams,
    filters,
    q,
    sort,
    pay,
    days,
    eligibility,
    filtersQuery,
    jobsQuery: `${filtersQuery}&sort=${sort}`,
  };
}

type WorkspaceAction = 'search' | 'first-search' | 'cancel' | 'undo' | 'dismiss-setup';
type Notice = {
  message: keyof typeof jobMessages;
  values?: MessageValues;
  jobId?: string;
  autoDismiss?: boolean;
  recoverFocus?: boolean;
  undo?:
    | { kind: 'decision'; id: string; version: string; eventId: number }
    | { kind: 'application'; id: string; eventId: number };
};

/** Every action the workspace can take on a job or a search, with its pending, error and notice state. */
export function useJobActions({
  queue,
  viewKey,
  browseQueryKey,
  jobs,
  activeSelection,
  setSelection,
}: {
  queue: keyof typeof JOB_VIEWS;
  viewKey: string;
  browseQueryKey: string[];
  jobs: JobRow[] | null;
  activeSelection: JobSelection;
  setSelection: Dispatch<SetStateAction<JobSelection>>;
}) {
  const queryClient = useQueryClient();
  const [error, setError] = useState('');
  const [notice, setNotice] = useState<Notice | null>(null);
  const clearNotice = useCallback(() => setNotice(null), []);
  const clearError = () => setError('');
  const refreshJobs = useCallback(
    (...keys: string[][]) => {
      void invalidateJobs(queryClient);
      for (const queryKey of keys) void refreshQueries(queryClient, queryKey);
    },
    [queryClient],
  );
  const refreshJob = (id: string) => refreshJobs(['job', id]);
  const {
    mutate: runAction,
    isPending: busy,
    variables: action,
  } = useMutation({
    mutationFn: ({
      perform,
    }: {
      target: string;
      jobAction?: JobAction;
      workspaceAction?: WorkspaceAction;
      /** `recoverFocus` is true when the action started from a keyboard-focused control. */
      perform: (recoverFocus: boolean) => Promise<void>;
    }) => perform(Boolean(document.activeElement?.matches(':focus-visible'))),
    onMutate: () => {
      clearError();
      setNotice((current) => (current?.undo ? current : null));
    },
    onError: (error) => setError(error.message),
  });
  const pendingAction = busy ? action?.workspaceAction : undefined;
  const workspaceAction = (
    workspaceAction: WorkspaceAction,
    perform: (recoverFocus: boolean) => Promise<void>,
  ) => runAction({ target: 'workspace', workspaceAction, perform });

  const search = (source: 'search' | 'first-search') =>
    workspaceAction(source, async () => {
      await startSearch(queryClient);
    });

  const cancelRun = (id: string) =>
    workspaceAction('cancel', () =>
      changeSearchRun(queryClient, id, 'cancel', () => {
        setNotice({ message: 'Run cancelled.' });
      }),
    );

  const dismissFirstSearch = () =>
    workspaceAction('dismiss-setup', async () => {
      await send('onboarding/dismiss', 'POST', {});
      await queryClient.invalidateQueries({ queryKey: ['run-latest'] });
    });

  async function updateBrowseJobs(update: (jobs: JobRow[]) => JobRow[]) {
    await queryClient.cancelQueries({ queryKey: browseQueryKey, exact: true });
    queryClient.setQueryData<JobBrowse>(
      browseQueryKey,
      (current) => current && { ...current, jobs: update(current.jobs) },
    );
  }

  async function removeFromQueue(id: string) {
    const rowId = activeSelection?.id === id ? selectedCardId(activeSelection) : id;
    await updateBrowseJobs((rows) => rows.filter((row) => row.id !== rowId));
    setSelection((current) =>
      current?.viewKey === viewKey && selectedCardId(current) === rowId ? null : current,
    );
  }

  /** Saves an application change, then patches the cached job and queue to match. */
  async function patchApplication(
    id: string,
    update: {
      status: ApplicationStatus;
      expected_status: ApplicationStatus;
      expected_event_id?: number | null;
      closed_at_stage?: ApplicationStage | null;
    },
  ) {
    const { event_id } = await send<{ event_id?: number | null }>(
      `jobs/${id}/application`,
      'PATCH',
      update,
    );
    const { status, closed_at_stage } = update;
    const jobKey = ['job', id];
    await queryClient.cancelQueries({ queryKey: jobKey });
    const cached = {
      status,
      ...(closed_at_stage !== undefined && { closed_at_stage }),
    };
    queryClient.setQueryData<JobDetail>(
      jobKey,
      (job) =>
        job && {
          ...job,
          ...cached,
          ...(status === NOT_APPLIED &&
            job.status !== NOT_APPLIED && {
              posting_clicked_at: null,
              application_prompt_dismissed: false,
            }),
          ...(event_id !== undefined && { application_event_id: event_id }),
        },
    );
    const changesQueue = queue === 'applications' ? status === NOT_APPLIED : status !== NOT_APPLIED;
    if (changesQueue) {
      await removeFromQueue(id);
    } else {
      await updateBrowseJobs((rows) =>
        rows.map((job) => (job.id === id ? { ...job, ...cached } : job)),
      );
    }
    return event_id;
  }

  const review = (job: JobDetail, decision: ReviewDecision) =>
    runAction({
      target: job.id,
      jobAction: decision,
      perform: async () => {
        const jobKey = ['job', job.id];
        try {
          await send(`jobs/${job.id}/review`, 'POST', {
            decision,
            version: job.version,
          });
          const answered = decision !== 'accept';
          if (answered) {
            await queryClient.cancelQueries({ queryKey: jobKey });
            queryClient.setQueryData<JobDetail>(
              jobKey,
              (current) => current && { ...current, profile_question: null },
            );
          }
          setNotice({
            message: answered ? 'Profile updated' : 'Job kept',
            jobId: job.id,
            recoverFocus: answered,
          });
          if (answered) await queryClient.invalidateQueries({ queryKey: ['profile'] });
        } finally {
          refreshJobs(['run-latest']);
          await refreshQueries(queryClient, jobKey);
        }
      },
    });

  const application = (
    job: JobDetail,
    status: ApplicationStatus,
    closedAtStage?: ApplicationStage | null,
  ) =>
    runAction({
      target: job.id,
      jobAction: 'application',
      perform: async (recoverFocus) => {
        try {
          const event_id = await patchApplication(job.id, {
            status,
            expected_status: job.status,
            closed_at_stage: closedAtStage,
            expected_event_id: job.application_event_id,
          });
          setNotice({
            jobId: job.id,
            message:
              status === SUBMITTED ? 'Application marked submitted' : 'Application status updated',
            recoverFocus,
            undo:
              event_id != null && status === SUBMITTED && job.status === NOT_APPLIED
                ? { kind: 'application', id: job.id, eventId: event_id }
                : undefined,
          });
        } finally {
          refreshJob(job.id);
        }
      },
    });

  const companyAction = (job: JobDetail, action: CompanyAction) =>
    runAction({
      target: job.id,
      jobAction: action,
      perform: async (recoverFocus) => {
        if (action === 'watch') {
          const result = await send<
            { mode: 'board' } | { mode: 'preferred'; criteria: SearchPreferencesData }
          >(`jobs/${job.id}/watch-company`, 'POST', {});
          if (result.mode === 'preferred') {
            await queryClient.cancelQueries({ queryKey: ['criteria'] });
            queryClient.setQueryData(['criteria'], result.criteria);
          }
          void queryClient.invalidateQueries({ queryKey: ['companies'] });
          setNotice({
            jobId: job.id,
            message:
              result.mode === 'board'
                ? 'Watching {company}.'
                : 'Added {company} to preferred employers.',
            values: { company: job.company },
          });
          return;
        }
        await send('companies/block', 'PUT', { name: job.company, blocked: true });
        const hidesJobs = queue === 'review' || queue === 'screened_out';
        if (hidesJobs) {
          const employer = job.company.trim().toLowerCase();
          const matches = (row: JobRow) => row.company.trim().toLowerCase() === employer;
          await updateBrowseJobs((rows) => rows.filter((row) => !matches(row)));
          setSelection((current) =>
            current?.viewKey === viewKey &&
            jobs?.some((row) => row.id === selectedCardId(current) && matches(row))
              ? null
              : current,
          );
        }
        refreshJobs(['companies']);
        setNotice({
          jobId: hidesJobs ? undefined : job.id,
          recoverFocus,
          message: 'Jobs from {company} are now hidden from the Job inbox and Screened out.',
          values: { company: job.company },
        });
      },
    });

  const decide: DecideJob = (job, action, reason) =>
    runAction({
      target: job.id,
      jobAction: action,
      perform: async (recoverFocus) => {
        try {
          const { decision_id } = await send<{ decision_id?: number }>(
            `jobs/${job.id}/${action}`,
            'POST',
            { version: job.version, reason, expected_status: job.status },
          );
          await removeFromQueue(job.id);
          refreshJobs(['job', job.id], ['screening-feedback']);
          setNotice({
            message: action === 'skip' ? 'Moved to Skipped.' : 'Restored to Job inbox.',
            recoverFocus,
            autoDismiss: action === 'skip',
            undo: decision_id
              ? { kind: 'decision', id: job.id, version: job.version, eventId: decision_id }
              : undefined,
          });
        } catch (error) {
          refreshJob(job.id);
          throw error;
        }
      },
    });

  const undo = () => {
    if (!notice?.undo) return;
    const undo = notice.undo;
    workspaceAction('undo', async (recoverFocus) => {
      try {
        if (undo.kind === 'decision') {
          await send(`jobs/${undo.id}/undo`, 'POST', {
            version: undo.version,
            decision_id: undo.eventId,
          });
        } else {
          await patchApplication(undo.id, {
            status: NOT_APPLIED,
            expected_status: SUBMITTED,
            expected_event_id: undo.eventId,
          });
        }
        setNotice({
          message: undo.kind === 'decision' ? 'Decision undone.' : 'Application status restored.',
          jobId: undo.kind === 'application' ? undo.id : undefined,
          recoverFocus,
        });
      } finally {
        refreshJobs(['job', undo.id], ['screening-feedback']);
      }
    });
  };

  return {
    action,
    application,
    busy,
    cancelRun,
    clearError,
    clearNotice,
    companyAction,
    decide,
    dismissFirstSearch,
    error,
    notice,
    pendingAction,
    refreshJobs,
    review,
    search,
    undo,
  };
}
