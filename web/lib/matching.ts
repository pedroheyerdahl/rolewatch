import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { apiQuery, refreshQueries, send } from './api-client';
import type { MatchingStatus } from './types';

const ACTIVE_POLL_MS = 3500;
const IDLE_POLL_MS = 30_000;
export const matchingQuery = apiQuery<MatchingStatus>('matching', ['matching']);

/** Whether matching still has work it can do now, as opposed to waiting for a limit or for billing. */
export function matchingBusy(status: MatchingStatus) {
  return status.matching || (status.checking.count > 0 && !status.checking.delay);
}

/** The account's matching status, polled while matching is busy, and also while idle when `idlePoll` is set. */
export function useMatchingStatus({
  enabled = true,
  idlePoll = true,
}: { enabled?: boolean; idlePoll?: boolean } = {}) {
  return useQuery({
    ...matchingQuery,
    enabled,
    refetchInterval: ({ state: { data } }) =>
      data && matchingBusy(data) ? ACTIVE_POLL_MS : idlePoll && IDLE_POLL_MS,
  });
}

/** Counts this page load as an inbox visit, so the inbox can say what is new since the previous one. */
export function useInboxVisit(inInbox: boolean) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!inInbox) return;
    // A visit that fails to save only leaves the new count running from the visit before.
    send('matching/visit', 'POST', {})
      // Replaces a first status request that may have read the previous visit.
      .then(() => refreshQueries(queryClient, matchingQuery.queryKey))
      .catch(() => undefined);
  }, [inInbox, queryClient]);
}
