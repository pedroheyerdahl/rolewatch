import { queryOptions } from '@tanstack/react-query';
import type { JobMetadata } from './types';

export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/${url}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
  if (!response.ok) {
    const problem: { detail?: unknown } | null = await response.json().catch(() => null);
    const detail = problem?.detail;
    if (typeof detail === 'string' && detail) throw new Error(detail);
    const messages = Array.isArray(detail)
      ? detail.flatMap((issue: unknown) =>
          issue && typeof issue === 'object' && 'msg' in issue && typeof issue.msg === 'string'
            ? [issue.msg]
            : [],
        )
      : [];
    throw new Error(messages.join('. ') || `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export function apiQuery<T>(url: string, queryKey: string[] = [url]) {
  return queryOptions({ queryKey, queryFn: ({ signal }) => api<T>(url, { signal }) });
}

export function jobMetadataQuery(filtersQuery = 'queue=review') {
  return apiQuery<JobMetadata>(`jobs/metadata?${filtersQuery}`, ['jobs', 'metadata', filtersQuery]);
}

export function send<T>(url: string, method: 'POST' | 'PUT' | 'PATCH', body: unknown) {
  return api<T>(url, { method, body: JSON.stringify(body) });
}

export function displayDate(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'In progress';
}
