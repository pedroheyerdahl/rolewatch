'use client';

import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { jobCountsQuery, refreshQueries } from '../lib/api-client';
import { matchingBusy, MatchingStatusContext, useMatchingStatus } from '../lib/matching';
import { BetaFeedback } from './product-feedback';
import { SearchPreferences } from './search-preferences';
import { ProfileEditor } from './profile-workflow';
import { JOB_VIEWS, WorkspaceSidebar } from './workspace-sidebar';
import type { WorkspaceAccount } from './account-menu';
import { useT } from './locale-provider';
import { workspaceMessages } from '../lib/workspace-messages';
import { RetryAlert } from './workflow-feedback';

const SETTINGS_TABS = {
  profile: { href: '/settings', label: 'Profile', setupTitle: 'Add your experience' },
  preferences: {
    href: '/settings/search-preferences',
    label: 'Search preferences',
    setupTitle: 'Confirm your search preferences',
  },
} as const;

function useSettingsTab(pathname: string) {
  const onboarding = useSearchParams().get('onboarding') === '1';
  const tab = Object.values(SETTINGS_TABS).find(({ href }) => href === pathname);
  return { tab, guidedSetup: !!tab?.setupTitle && onboarding };
}

export function SettingsHeader() {
  const t = useT(workspaceMessages);
  const pathname = usePathname();
  const { tab, guidedSetup } = useSettingsTab(pathname);
  const setupHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (guidedSetup) setupHeading.current?.focus();
  }, [tab, guidedSetup]);

  if (!tab) return null;

  return (
    <>
      <header className="app-toolbar">
        <div>
          {guidedSetup && (
            <Link className="guided-setup-back" href="/inbox">
              {t('Back to first search')}
            </Link>
          )}
          <h1 ref={setupHeading} tabIndex={guidedSetup ? -1 : undefined}>
            {t(guidedSetup && tab.setupTitle ? tab.setupTitle : tab.label)}
          </h1>
        </div>
      </header>
      {!guidedSetup && (
        <nav className="workspace-tabs" aria-label={t('Settings')}>
          {Object.values(SETTINGS_TABS).map((item) => (
            <Link
              key={item.href}
              href={item.href}
              aria-current={item === tab ? 'page' : undefined}
              prefetch={false}
            >
              {t(item.label)}
            </Link>
          ))}
        </nav>
      )}
    </>
  );
}

export default function Workspace({
  account,
  canAdmin,
  betaNoticeDismissed,
  signOutAction,
  children,
}: {
  account?: WorkspaceAccount;
  canAdmin: boolean;
  betaNoticeDismissed: boolean;
  signOutAction?: () => Promise<void>;
  children: ReactNode;
}) {
  const t = useT(workspaceMessages);
  const pathname = usePathname();
  const { tab, guidedSetup } = useSettingsTab(pathname);
  const isProfile = tab === SETTINGS_TABS.profile;
  const isPreferences = tab === SETTINGS_TABS.preferences;
  const isJobQueue = Object.values(JOB_VIEWS).some(({ href }) => pathname === href);
  const inInbox = pathname === JOB_VIEWS.review.href;
  const inScreenedOut = pathname === JOB_VIEWS.screened_out.href;
  const [fullSearchCompleted, setFullSearchCompleted] = useState(false);
  const waitingForBanner = !betaNoticeDismissed && !fullSearchCompleted;
  const followsMatching = inInbox || inScreenedOut;
  const status = useMatchingStatus(inInbox, followsMatching, waitingForBanner);
  const { data: matching, refetch: refetchMatching } = status;
  const checkingJobs = matching !== undefined && matchingBusy(matching);
  const inboxRevision = matching?.inbox_revision;
  const queryClient = useQueryClient();
  const previousPathname = useRef(pathname);
  useEffect(() => {
    if (previousPathname.current === pathname) return;
    previousPathname.current = pathname;
    if (inScreenedOut || (!inInbox && waitingForBanner))
      void refetchMatching({ cancelRefetch: false });
  }, [inInbox, inScreenedOut, pathname, refetchMatching, waitingForBanner]);
  // Keep the banner once the first search completes, whichever page is open.
  if (matching?.onboarding.search_completed && !fullSearchCompleted) setFullSearchCompleted(true);
  const countsQuery = useQuery(jobCountsQuery());
  const lastMatch = useRef<{ revision: bigint; busy: boolean; following: boolean } | undefined>(
    undefined,
  );
  useEffect(() => {
    const previous = lastMatch.current;
    if (inboxRevision === undefined) return;
    const revision = BigInt(inboxRevision);
    lastMatch.current = { revision, busy: checkingJobs, following: followsMatching };
    if (!previous) return;
    const advanced = revision > previous.revision;
    const settled = previous.busy && !checkingJobs;
    // Leaving a matching view can stop polling before we see settlement.
    const leavingActiveMatching = previous.following && !followsMatching && previous.busy;
    const countsKey = jobCountsQuery().queryKey;
    if (leavingActiveMatching || settled || (advanced && !checkingJobs)) {
      void refreshQueries(queryClient, countsKey);
    } else if (advanced) {
      void queryClient.refetchQueries(
        { queryKey: countsKey, type: 'active', stale: true },
        { cancelRefetch: false },
      );
    }
  }, [checkingJobs, followsMatching, inboxRevision, queryClient]);
  const [visitedProfile, setVisitedProfile] = useState(isProfile);
  const [visitedPreferences, setVisitedPreferences] = useState(isPreferences);

  // Keep the editors mounted after their first visit so drafts survive navigation.
  if (isProfile && !visitedProfile) setVisitedProfile(true);
  if (isPreferences && !visitedPreferences) setVisitedPreferences(true);

  return (
    <BetaFeedback initiallyDismissed={betaNoticeDismissed} showBanner={fullSearchCompleted}>
      <div className="app-shell">
        <a className="skip-link" href="#main-content">
          {t('Skip to content')}
        </a>
        <WorkspaceSidebar
          pathname={pathname}
          settingsActive={!!tab}
          totals={countsQuery.data?.totals}
          account={account}
          canAdmin={canAdmin}
          signOutAction={signOutAction}
        />
        <main id="main-content" className="app-main" tabIndex={-1}>
          {(countsQuery.isLoadingError || (isJobQueue && countsQuery.isRefetchError)) && (
            <RetryAlert
              error={t('Couldn’t load inbox counts.')}
              onRetry={() => void countsQuery.refetch()}
            />
          )}
          <MatchingStatusContext value={status}>{children}</MatchingStatusContext>
          {visitedProfile && (
            <div id="experience" hidden={!isProfile}>
              <ProfileEditor active={isProfile} guidedSetup={isProfile && guidedSetup} />
            </div>
          )}
          {visitedPreferences && (
            <div hidden={!isPreferences}>
              <SearchPreferences
                active={isPreferences}
                guidedSetup={isPreferences && guidedSetup}
              />
            </div>
          )}
        </main>
      </div>
    </BetaFeedback>
  );
}
