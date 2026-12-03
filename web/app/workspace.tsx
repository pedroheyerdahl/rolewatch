'use client';

import { useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { jobMetadataQuery } from './api-client';
import type { JobMetadata } from './types';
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

export default function Workspace({ account, signOutAction }: { account?: WorkspaceAccount; signOutAction?: () => Promise<void> }) {
  const searchParams = useSearchParams();
  const view = searchParams.get('view');
  const settingsTab = SETTINGS_TABS.find(({ id }) => id === view);
  const section = settingsTab?.id ?? (view === 'runs' || view === 'feedback' || view === 'stats' ? view : 'jobs');
  const jobView = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue')) ?? JOB_VIEWS[0];
  const guidedSetup = (section === 'profile' || section === 'criteria') && searchParams.get('onboarding') === '1';
  const setupHeading = useRef<HTMLHeadingElement>(null);
  const [totals, setTotals] = useState<JobMetadata['totals']>();
  const { data: metadata } = useQuery({
    ...jobMetadataQuery(),
    enabled: section !== 'jobs' && !totals,
  });
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  const [visitedCriteria, setVisitedCriteria] = useState(section === 'criteria');

  // Keep the editors mounted after their first visit so drafts survive navigation.
  useEffect(() => {
    if (section === 'profile') setVisitedProfile(true);
    if (section === 'criteria') setVisitedCriteria(true);
  }, [section]);

  useEffect(() => {
    if (guidedSetup) setupHeading.current?.focus();
  }, [guidedSetup, section]);

  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <WorkspaceSidebar section={section} queue={jobView.id} setup={!!settingsTab} totals={totals ?? metadata?.totals}
      account={account} signOutAction={signOutAction} />
    <main id="main-content" className="app-main" tabIndex={-1}>
      {section === 'jobs' || section === 'runs' ? (
        <JobWorkspace key={section === 'jobs' ? jobView.id : section} section={section} jobView={jobView}
          onTotalsChange={setTotals} />
      ) : (
        <header className="app-toolbar"><div>
          {guidedSetup && <WorkspaceLink className="setup-back" href="/"
            onNavigate={() => window.scrollTo(0, 0)}>Back to first search</WorkspaceLink>}
          <h1 ref={setupHeading} tabIndex={guidedSetup ? -1 : undefined}>{guidedSetup && section === 'profile' ? 'Add your experience'
            : guidedSetup && section === 'criteria' ? 'Confirm your search preferences'
            : settingsTab?.label ?? (section === 'stats' ? 'Stats and trends' : 'Screening feedback')}</h1>
        </div></header>
      )}
      {settingsTab && !guidedSetup && <nav className="setup-tabs" aria-label="Settings">{SETTINGS_TABS.map(({ id, label }) =>
        <WorkspaceLink key={id} href={`/?view=${id}`} aria-current={section === id ? 'page' : undefined}>{label}</WorkspaceLink>)}</nav>}
      {(visitedProfile || section === 'profile') && <div id="experience" hidden={section !== 'profile'}>
        <ProfileEditor guidedSetup={guidedSetup} active={section === 'profile'} />
      </div>}
      {(visitedCriteria || section === 'criteria') && <div hidden={section !== 'criteria'}>
        <CriteriaEditor active={section === 'criteria'} continueOnSave={guidedSetup} />
      </div>}
      {section === 'schedule' && <>
        <SearchSchedule />
        <WorkspaceLink href="/?view=runs">View search runs</WorkspaceLink>
      </>}
      {section === 'feedback' && <ScreeningFeedback />}
      {section === 'stats' && <p className="section-intro">Application activity and outcomes will appear here.</p>}
    </main>
  </div>;
}
