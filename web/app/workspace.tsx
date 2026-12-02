'use client';

import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';
import type { JobBrowse } from './types';
import { JobWorkspace } from './job-workspace';
import { ScreeningFeedback } from './jobs-workflow';
import { CriteriaEditor } from './criteria-workflow';
import { ProfileEditor } from './profile-workflow';
import RankingHistory from './ranking-history';
import { WorkspaceLink } from './workspace-link';
import { JOB_VIEWS, WorkspaceSidebar } from './workspace-sidebar';
import { SearchSchedule } from './search-schedule';
import { CompanySettings } from './company-settings';

const SETTINGS_TABS = [
  { id: 'profile', label: 'Profile' },
  { id: 'criteria', label: 'Search preferences' },
  { id: 'schedule', label: 'Schedule' },
] as const;

export default function Workspace({ signOutAction }: { signOutAction?: () => Promise<void> }) {
  const searchParams = useSearchParams();
  const requestedView = searchParams.get('view');
  const view = requestedView === 'companies' || (requestedView === 'profile' && searchParams.get('step') === 'preferences')
    ? 'criteria' : requestedView;
  const settingsTab = SETTINGS_TABS.find(({ id }) => id === view);
  const section = settingsTab?.id ?? (view === 'activity' || view === 'runs' ? 'runs'
    : view === 'feedback' || view === 'baseline' ? view : 'jobs');
  const jobView = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue')) ?? JOB_VIEWS[0];
  const guidedSetup = searchParams.get('onboarding') === '1';
  const [totals, setTotals] = useState<JobBrowse['totals']>();
  const [jobRevision, setJobRevision] = useState(0);
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  const [visitedCriteria, setVisitedCriteria] = useState(section === 'criteria');
  const onBackgroundChange = useCallback(() => setJobRevision(revision => revision + 1), []);

  // Keep the editors mounted after their first visit so drafts survive navigation.
  useEffect(() => {
    if (section === 'profile') setVisitedProfile(true);
    if (section === 'criteria') setVisitedCriteria(true);
  }, [section]);

  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <WorkspaceSidebar section={section} queue={jobView.id} setup={!!settingsTab} totals={totals}
      signOutAction={signOutAction} />
    <main id="main-content" className="app-main" tabIndex={-1}>
      {section === 'jobs' || section === 'runs' ? (
        <JobWorkspace key={section === 'jobs' ? jobView.id : section} section={section} jobView={jobView}
          onTotalsChange={setTotals} revision={jobRevision} onBackgroundChange={onBackgroundChange} />
      ) : (
        <header className="app-toolbar"><div><h1>
          {settingsTab?.label ?? (section === 'feedback' ? 'Screening feedback' : 'Ranking history')}
        </h1></div></header>
      )}
      {settingsTab && <nav className="setup-tabs" aria-label="Settings">{SETTINGS_TABS.map(({ id, label }) =>
        <WorkspaceLink key={id} href={`/?view=${id}`} aria-current={section === id ? 'page' : undefined}>{label}</WorkspaceLink>)}</nav>}
      {(visitedProfile || section === 'profile') && <div id="experience" hidden={section !== 'profile'}>
        <ProfileEditor guidedSetup={guidedSetup} />
      </div>}
      {(visitedCriteria || section === 'criteria') && <div hidden={section !== 'criteria'}>
        <CriteriaEditor continueOnSave={guidedSetup} scrollToCompanies={requestedView === 'companies'} />
        {section === 'criteria' && <div id="companies"><CompanySettings /></div>}
      </div>}
      {section === 'schedule' && <>
        <SearchSchedule />
        <WorkspaceLink href="/?view=runs">View search runs</WorkspaceLink>
      </>}
      {section === 'feedback' && <ScreeningFeedback />}
      {section === 'baseline' && <RankingHistory />}
    </main>
  </div>;
}
