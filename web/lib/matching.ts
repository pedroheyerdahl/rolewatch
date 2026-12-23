import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createContext, useEffect, useState } from 'react';
import { apiQuery, send } from './api-client';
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

export function useMatchingStatus(
  inInbox: boolean,
  poll: 'matching' | 'revision' | false,
  waitingForBanner: boolean,
) {
  const client = useQueryClient();
  const [visitSettled, setVisitSettled] = useState(false);
  if (!inInbox && visitSettled) setVisitSettled(false);
  const status = useQuery({
    ...matchingQuery,
    enabled: inInbox ? visitSettled : !!poll || waitingForBanner,
    refetchInterval: ({ state: { data } }) =>
      poll !== 'revision' && data && matchingBusy(data) ? ACTIVE_POLL_MS : !!poll && IDLE_POLL_MS,
  });
  useEffect(() => {
    if (!inInbox) return;
    let current = true;
    // The query observer is disabled before resetting its previous status.
    void client.resetQueries({ queryKey: matchingQuery.queryKey, exact: true });
    // Bound the wait for status without interrupting the visit write.
    const deadline = setTimeout(() => setVisitSettled(true), VISIT_TIMEOUT_MS);
    void send('matching/visit', 'POST', {})
      .catch(() => undefined)
      .finally(() => {
        clearTimeout(deadline);
        if (current) setVisitSettled(true);
      });
    return () => {
      clearTimeout(deadline);
      current = false;
    };
  }, [client, inInbox]);
  return status;
}
