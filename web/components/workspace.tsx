'use client';

import { useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { jobCountsQuery } from '../lib/api-client';
import { PilotAdmin } from './pilot-admin';
import { JobWorkspace } from './job-workspace';
import { SearchRuns } from './search-runs';
import { StatsTrends } from './stats-trends';
import { ScreeningFeedback } from './screening-feedback';
import { SearchPreferences } from './search-preferences';
import { ProfileEditor } from './profile-workflow';
import { WorkspaceLink, workspaceHref, GUIDED_SETUP_PARAM, workspaceView } from './workspace-link';
import { JOB_VIEWS, WorkspaceSidebar } from './workspace-sidebar';
import { SearchSchedule } from './search-schedule';
import type { WorkspaceAccount } from './account-menu';
import { RetryAlert } from './workflow-feedback';

const SETTINGS_TABS = [
  { id: 'profile', label: 'Profile' },
  { id: 'search-preferences', label: 'Search preferences' },
  { id: 'schedule', label: 'Schedule' },
] as const;

export default function Workspace({
  account,
  canAdmin,
  signOutAction,
}: {
  account?: WorkspaceAccount;
  canAdmin: boolean;
  signOutAction?: () => Promise<void>;
}) {
  const searchParams = useSearchParams();
  const view = workspaceView(searchParams.get('view'));
  const settingsTab = SETTINGS_TABS.find(({ id }) => id === view);
  const section = view ?? 'jobs';
  const jobView = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue')) ?? JOB_VIEWS[0];
  const guidedSetup =
    (section === 'profile' || section === 'search-preferences') &&
    searchParams.get(GUIDED_SETUP_PARAM) === '1';
  const setupHeading = useRef<HTMLHeadingElement>(null);
  const countsQuery = useQuery({ ...jobCountsQuery(), enabled: section !== 'admin' });
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  const [visitedPreferences, setVisitedPreferences] = useState(section === 'search-preferences');

  // Keep the editors mounted after their first visit so drafts survive navigation.
  if (section === 'profile' && !visitedProfile) setVisitedProfile(true);
  if (section === 'search-preferences' && !visitedPreferences) setVisitedPreferences(true);

  useEffect(() => {
    if (guidedSetup) setupHeading.current?.focus();
  }, [guidedSetup, section]);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <WorkspaceSidebar
        section={section}
        queue={jobView.id}
        settings={!!settingsTab}
        totals={countsQuery.data?.totals}
        account={account}
        canAdmin={canAdmin}
        signOutAction={signOutAction}
      />
      <main id="main-content" className="app-main" tabIndex={-1}>
        {section === 'jobs' && countsQuery.isError && (
          <RetryAlert
            error="Couldn’t load inbox counts."
            onRetry={() => void countsQuery.refetch()}
          />
        )}
        {section === 'jobs' ? (
          <JobWorkspace key={jobView.id} jobView={jobView} />
        ) : section === 'runs' ? (
          <SearchRuns />
        ) : section === 'stats' ? (
          <StatsTrends />
        ) : section === 'admin' ? (
          canAdmin ? (
            <PilotAdmin />
          ) : (
            <div className="panel">
              <h1>Admin</h1>
              <p>This page is only available to the Rolewatch admin.</p>
            </div>
          )
        ) : (
          <header className="app-toolbar">
            <div>
              {guidedSetup && (
                <WorkspaceLink
                  className="guided-setup-back"
                  href="/app"
                  onNavigate={() => window.scrollTo(0, 0)}
                >
                  Back to first search
                </WorkspaceLink>
              )}
              <h1 ref={setupHeading} tabIndex={guidedSetup ? -1 : undefined}>
                {guidedSetup && section === 'profile'
                  ? 'Add your experience'
                  : guidedSetup && section === 'search-preferences'
                    ? 'Confirm your search preferences'
                    : (settingsTab?.label ?? 'Screening feedback')}
              </h1>
            </div>
          </header>
        )}
        {settingsTab && !guidedSetup && (
          <nav className="workspace-tabs" aria-label="Settings">
            {SETTINGS_TABS.map(({ id, label }) => (
              <WorkspaceLink
                key={id}
                href={workspaceHref(id)}
                aria-current={section === id ? 'page' : undefined}
              >
                {label}
              </WorkspaceLink>
            ))}
          </nav>
        )}
        {(visitedProfile || section === 'profile') && (
          <div id="experience" hidden={section !== 'profile'}>
            <ProfileEditor guidedSetup={guidedSetup} active={section === 'profile'} />
          </div>
        )}
        {(visitedPreferences || section === 'search-preferences') && (
          <div hidden={section !== 'search-preferences'}>
            <SearchPreferences
              active={section === 'search-preferences'}
              guidedSetup={guidedSetup}
            />
          </div>
        )}
        {section === 'schedule' && (
          <>
            <SearchSchedule />
            <WorkspaceLink href={workspaceHref('runs')}>View search runs</WorkspaceLink>
          </>
        )}
        {section === 'feedback' && <ScreeningFeedback />}
      </main>
    </div>
  );
}
