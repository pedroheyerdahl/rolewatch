import { queryOptions } from '@tanstack/react-query';

export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/${url}`, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } });
  if (!response.ok) {
    const problem: { detail?: unknown } = await response.json().catch(() => ({}));
    throw new Error(typeof problem.detail === 'string' ? problem.detail : `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export function apiQuery<T>(url: string, queryKey: string[] = [url]) {
  return queryOptions({ queryKey, queryFn: ({ signal }) => api<T>(url, { signal }) });
}

export function send<T>(url: string, method: 'POST' | 'PUT', body: unknown) {
  return api<T>(url, { method, body: JSON.stringify(body) });
}

export function displayDate(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'In progress';
}
