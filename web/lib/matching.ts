import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createContext, useEffect, useState } from 'react';
import { api, apiQuery } from './api-client';
import type { MatchingStatus } from './types';

const ACTIVE_POLL_MS = 3500;
const IDLE_POLL_MS = 30_000;
const VISIT_TIMEOUT_MS = 5_000;
export const matchingQuery = apiQuery<MatchingStatus>('matching', ['matching']);

/** Whether matching still has work it can do now, as opposed to waiting for a limit or for billing. */
export function matchingBusy(status: MatchingStatus) {
  return status.matching || (status.checking.count > 0 && !status.checking.delay);
}

export const MatchingStatusContext = createContext<ReturnType<typeof useMatchingStatus> | null>(
  null,
);

export function useMatchingStatus(inInbox: boolean, idlePoll: boolean, waitingForBanner: boolean) {
  const client = useQueryClient();
  const [visitSettled, setVisitSettled] = useState(false);
  if (!inInbox && visitSettled) setVisitSettled(false);
  useEffect(() => {
    if (!inInbox) return;
    let current = true;
    // Drop a status fetched on another screen before the visit can advance the count.
    void client.resetQueries({ queryKey: matchingQuery.queryKey, exact: true });
    void api('matching/visit', { method: 'POST', signal: AbortSignal.timeout(VISIT_TIMEOUT_MS) })
      .catch(() => undefined)
      .then(() => {
        if (current) setVisitSettled(true);
      });
    return () => {
      current = false;
    };
  }, [client, inInbox]);
  return useQuery({
    ...matchingQuery,
    enabled: inInbox ? visitSettled : idlePoll || waitingForBanner,
    refetchInterval: ({ state: { data } }) =>
      data && matchingBusy(data) ? ACTIVE_POLL_MS : idlePoll && IDLE_POLL_MS,
  });
}
