'use client';

import { useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { jobMetadataQuery } from './api-client';
import type { JobMetadata } from './types';
import { PilotAdmin } from './pilot-admin';
import { JobWorkspace } from './job-workspace';
import { ScreeningFeedback } from './screening-feedback';
import { CriteriaEditor } from './criteria-workflow';
import { ProfileEditor } from './profile-workflow';
import { WorkspaceLink } from './workspace-link';
import { JOB_VIEWS, WorkspaceSidebar } from './workspace-sidebar';
import { SearchSchedule } from './search-schedule';
import type { WorkspaceAccount } from './account-menu';

const SETTINGS_TABS = [
  { id: 'profile', label: 'Profile' },
  { id: 'criteria', label: 'Search preferences' },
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
  const view = searchParams.get('view');
  const settingsTab = SETTINGS_TABS.find(({ id }) => id === view);
  const section =
    settingsTab?.id ?? (view === 'runs' || view === 'feedback' || view === 'admin' ? view : 'jobs');
  const jobView = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue')) ?? JOB_VIEWS[0];
  const guidedSetup =
    (section === 'profile' || section === 'criteria') && searchParams.get('onboarding') === '1';
  const setupHeading = useRef<HTMLHeadingElement>(null);
  const [totals, setTotals] = useState<JobMetadata['totals']>();
  const { data: metadata } = useQuery({
    ...jobMetadataQuery(),
    enabled: section !== 'jobs' && section !== 'admin' && !totals,
  });
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  const [visitedCriteria, setVisitedCriteria] = useState(section === 'criteria');

  // Keep the editors mounted after their first visit so drafts survive navigation.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Keep the editor and its draft mounted after leaving this tab.
    if (section === 'profile') setVisitedProfile(true);
    if (section === 'criteria') setVisitedCriteria(true);
  }, [section]);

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
        setup={!!settingsTab}
        totals={totals ?? metadata?.totals}
        account={account}
        canAdmin={canAdmin}
        signOutAction={signOutAction}
      />
      <main id="main-content" className="app-main" tabIndex={-1}>
        {section === 'jobs' || section === 'runs' ? (
          <JobWorkspace
            key={section === 'jobs' ? jobView.id : section}
            section={section}
            jobView={jobView}
            onTotalsChange={setTotals}
          />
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
                  className="setup-back"
                  href="/app"
                  onNavigate={() => window.scrollTo(0, 0)}
                >
                  Back to first search
                </WorkspaceLink>
              )}
              <h1 ref={setupHeading} tabIndex={guidedSetup ? -1 : undefined}>
                {guidedSetup && section === 'profile'
                  ? 'Add your experience'
                  : guidedSetup && section === 'criteria'
                    ? 'Confirm your search preferences'
                    : (settingsTab?.label ?? 'Screening feedback')}
              </h1>
            </div>
          </header>
        )}
        {settingsTab && !guidedSetup && (
          <nav className="setup-tabs" aria-label="Settings">
            {SETTINGS_TABS.map(({ id, label }) => (
              <WorkspaceLink
                key={id}
                href={`/app?view=${id}`}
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
        {(visitedCriteria || section === 'criteria') && (
          <div hidden={section !== 'criteria'}>
            <CriteriaEditor active={section === 'criteria'} continueOnSave={guidedSetup} />
          </div>
        )}
        {section === 'schedule' && (
          <>
            <SearchSchedule />
            <WorkspaceLink href="/app?view=runs">View search runs</WorkspaceLink>
          </>
        )}
        {section === 'feedback' && <ScreeningFeedback />}
      </main>
    </div>
  );
}
