import { queryOptions, type QueryClient } from '@tanstack/react-query';
import type { JobCounts, JobMetadata } from './types';

// A lapsed session or a blocked workspace can't be retried, so the request ends on the sign-in page.
const signInProblems: Record<number, string> = { 401: '/sign-in', 423: '/sign-in?problem=blocked' };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/${url}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
  if (response.status in signInProblems) window.location.assign(signInProblems[response.status]);
  if (!response.ok) {
    const problem: { detail?: unknown } | null = await response.json().catch(() => null);
    const detail = problem?.detail;
    if (typeof detail === 'string' && detail) throw new ApiError(detail, response.status);
    const messages = Array.isArray(detail)
      ? detail.flatMap((issue: unknown) =>
          issue && typeof issue === 'object' && 'msg' in issue && typeof issue.msg === 'string'
            ? [issue.msg]
            : [],
        )
      : [];
    throw new ApiError(
      messages.join('. ') || `Request failed (${response.status})`,
      response.status,
    );
  }
  return response.json() as Promise<T>;
}

export function apiQuery<T>(url: string, queryKey: string[] = [url]) {
  return queryOptions({ queryKey, queryFn: ({ signal }) => api<T>(url, { signal }) });
}

export const countRefreshOptions = { staleTime: 30_000, refetchOnWindowFocus: 'always' } as const;

export const jobCountsQuery = {
  ...apiQuery<{ totals: JobCounts }>('jobs/metadata?scope=queues', ['jobs', 'counts']),
  ...countRefreshOptions,
};

export function jobMetadataQuery(filtersQuery: string) {
  return {
    ...apiQuery<JobMetadata>(`jobs/metadata?scope=filtered&${filtersQuery}`, [
      'jobs',
      'facets',
      filtersQuery,
    ]),
    ...countRefreshOptions,
  };
}

export async function refreshQueries(queryClient: QueryClient, queryKey: readonly string[]) {
  const filter = { queryKey };
  // Replace even a first request that captured the old results.
  await queryClient.cancelQueries(filter);
  return queryClient.invalidateQueries(filter);
}

export function invalidateJobLists(queryClient: QueryClient) {
  void refreshQueries(queryClient, ['jobs', 'facets']);
  return refreshQueries(queryClient, ['jobs', 'browse']);
}

export function invalidateJobs(queryClient: QueryClient) {
  void refreshQueries(queryClient, jobCountsQuery.queryKey);
  return invalidateJobLists(queryClient);
}

export function send<T>(url: string, method: 'POST' | 'PUT' | 'PATCH', body: unknown) {
  return api<T>(url, { method, body: JSON.stringify(body) });
}
