'use client';

import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery } from '../lib/api-client';
import { ApplicationFlow, type ApplicationReport } from './application-flow';
import { RetryAlert } from './workflow-feedback';
import Link from 'next/link';

const periods = [
  { days: '90', label: 'Last 90 days' },
  { days: '30', label: 'Last 30 days' },
  { days: 'all', label: 'All time' },
] as const;
type Period = (typeof periods)[number];
const skillReportsKey = ['stats', 'skills'] as const;

function skillReportUrl({ days }: Period) {
  return `stats/skills?days=${days}`;
}

const fitLabels = {
  documented: 'Documented',
  partial: 'Partial evidence',
  missing: 'Not in profile',
};
type Skill = {
  id: string;
  name: string;
  fit: keyof typeof fitLabels;
  postings: number;
  suggestion: string | null;
  profile_evidence: string[];
  examples: { id: string; title: string; company: string; quote: string }[];
};
type SkillGroup = { applications: number; available: number; analyzed: number; skills: Skill[] };
type SkillReport = {
  has_profile: boolean;
  model_available: boolean;
  all: SkillGroup;
  roles: (SkillGroup & { id: string; title: string })[];
};

function SkillEvidence({ skill, analyzed }: { skill: Skill; analyzed: number }) {
  return (
    <aside className="stats-evidence" aria-label="Selected skill evidence">
      <span className="tag stats-fit" data-fit={skill.fit}>
        {fitLabels[skill.fit]}
      </span>
      <h3>{skill.name}</h3>
      <p className="stats-meta">
        Requested in {skill.postings} of {analyzed} analyzed postings
      </p>
      {skill.fit !== 'documented' && (
        <>
          <h4>{skill.fit === 'partial' ? 'What to strengthen' : 'What to build'}</h4>
          <p>
            {skill.suggestion ||
              `Build or document a concrete example of your work with ${skill.name}.`}
          </p>
        </>
      )}
      <h4>Profile evidence</h4>
      {skill.profile_evidence.length ? (
        <ul className="stats-meta">
          {skill.profile_evidence.map((fact, index) => (
            <li key={index}>{fact}</li>
          ))}
        </ul>
      ) : (
        <p className="stats-meta">No supporting evidence in your saved profile.</p>
      )}
      <h4>
        {skill.examples.length === 1
          ? 'Example from an applied role'
          : 'Examples from applied roles'}
      </h4>
      {skill.examples.map(({ id, title, company, quote }) => (
        <figure key={id}>
          <blockquote>{quote}</blockquote>
          <figcaption>
            {title} · {company}
          </figcaption>
        </figure>
      ))}
    </aside>
  );
}

function Skills({
  report,
  runningPeriodLabel,
  progress,
  onAnalyze,
  error,
}: {
  report: SkillReport;
  runningPeriodLabel: string | undefined;
  progress: number;
  onAnalyze: () => void;
  error: Error | null;
}) {
  const [roleId, setRoleId] = useState<string | null>(null);
  const [skillId, setSkillId] = useState<string | null>(null);
  const role = report.roles.find(({ id }) => id === roleId);
  const group = role ?? report.all;
  const selected =
    group.skills.find(({ id }) => id === skillId) ??
    group.skills.find(({ fit }) => fit !== 'documented') ??
    group.skills[0];
  const remaining = report.all.available - report.all.analyzed;
  const busy = runningPeriodLabel !== undefined;
  const chooseRole = (id: string | null) => {
    setRoleId(id);
    setSkillId(null);
  };

  return (
    <section className="panel stats-skills" aria-labelledby="stats-skills-heading">
      <div className="stats-skills-head">
        <div>
          <h2 id="stats-skills-heading">Skills for your target roles</h2>
          <p className="stats-meta" role="status">
            {busy && progress
              ? `Analyzed ${progress} more ${progress === 1 ? 'posting' : 'postings'}…`
              : `${group.analyzed} of ${group.applications} applied postings analyzed`}
          </p>
        </div>
        {report.has_profile && report.model_available && (remaining > 0 || busy) && (
          <button type="button" onClick={onAnalyze} disabled={busy} aria-busy={busy || undefined}>
            {runningPeriodLabel
              ? `Analyzing skills (${runningPeriodLabel})…`
              : report.all.analyzed
                ? 'Analyze remaining postings'
                : 'Analyze skills'}
          </button>
        )}
      </div>
      {error && <RetryAlert error={error.message} onRetry={onAnalyze} />}
      {report.all.applications === 0 ? (
        <p className="stats-meta">No applications in this period.</p>
      ) : !report.has_profile ? (
        <p className="stats-meta">
          Add experience in <Link href="/settings">Profile</Link> to compare it with your
          applications.
        </p>
      ) : !report.all.available ? (
        <p className="stats-meta">These applications have no saved job descriptions to analyze.</p>
      ) : (
        <>
          {!report.model_available && remaining > 0 && (
            <p className="stats-meta">Skill analysis is currently unavailable.</p>
          )}
          <div className="stats-roles" role="group" aria-label="Most applied-to job titles">
            <button
              type="button"
              className="quiet"
              aria-pressed={!role}
              onClick={() => chooseRole(null)}
            >
              All roles <span>{report.all.applications}</span>
            </button>
            {report.roles.map(({ id, title, applications }) => (
              <button
                key={id}
                type="button"
                className="quiet"
                aria-pressed={role?.id === id}
                onClick={() => chooseRole(id)}
              >
                {title} <span>{applications}</span>
              </button>
            ))}
          </div>
          {group.available < group.applications && (
            <p className="stats-meta">
              Only {group.available} of these postings have a saved description.
            </p>
          )}
          {selected ? (
            <div className="stats-skill-layout">
              <div
                className="stats-skill-list"
                role="group"
                aria-label="Skills ranked by posting frequency"
              >
                <div className="stats-skill-columns" aria-hidden="true">
                  <span>Skill</span>
                  <span>Postings</span>
                  <span>Profile evidence</span>
                </div>
                {group.skills.map((skill) => (
                  <button
                    key={skill.id}
                    type="button"
                    className="stats-skill-columns stats-skill-row"
                    aria-pressed={skill.id === selected.id}
                    aria-label={`${skill.name}, ${skill.postings} of ${group.analyzed} postings, ${fitLabels[skill.fit]}`}
                    onClick={() => setSkillId(skill.id)}
                  >
                    <span>{skill.name}</span>
                    <span>{skill.postings}</span>
                    <span className="tag stats-fit" data-fit={skill.fit}>
                      {fitLabels[skill.fit]}
                    </span>
                  </button>
                ))}
              </div>
              <SkillEvidence skill={selected} analyzed={group.analyzed} />
            </div>
          ) : (
            <p className="stats-meta">
              {group.analyzed
                ? 'No named skill requirements were found in these analyzed postings.'
                : 'Analyze the saved job descriptions to find recurring skills and compare them with your profile.'}
            </p>
          )}
        </>
      )}
    </section>
  );
}

export function StatsTrends() {
  const [period, setPeriod] = useState<Period>(periods[0]);
  const [tab, setTab] = useState<'applications' | 'skills'>('applications');
  const [progress, setProgress] = useState(0);
  const queryClient = useQueryClient();
  const controller = useRef<AbortController>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const applications = useQuery({
    ...apiQuery<ApplicationReport>(`stats/applications?days=${period.days}`),
    enabled: tab === 'applications',
  });
  const skills = useQuery({
    ...apiQuery<SkillReport>(skillReportUrl(period), [...skillReportsKey, period.days]),
    enabled: tab === 'skills',
  });
  const analysis = useMutation({
    mutationFn: async (analysisPeriod: Period) => {
      const request = new AbortController();
      controller.current = request;
      setProgress(0);
      try {
        let more = true;
        while (more && !request.signal.aborted) {
          const result = await api<{ saved: number; more: boolean; analysis_error?: string }>(
            skillReportUrl(analysisPeriod),
            {
              method: 'POST',
              signal: request.signal,
            },
          );
          setProgress((count) => count + result.saved);
          if (result.analysis_error) throw new Error(result.analysis_error);
          more = result.more;
        }
      } finally {
        controller.current = null;
        const reports = { queryKey: skillReportsKey };
        // Discard reports requested before the batch saved its results.
        await queryClient.cancelQueries(reports);
        await queryClient.invalidateQueries(reports);
      }
    },
  });
  const activeQuery = tab === 'applications' ? applications : skills;
  const analysisForPeriod = analysis.variables === period;
  const runningPeriodLabel = analysis.isPending ? analysis.variables?.label : undefined;

  return (
    <div className="page-section stats-page">
      <header className="app-toolbar stats-toolbar">
        <h1>Stats &amp; Trends</h1>
        <div className="stats-period">
          <select
            className="control-picker"
            aria-label="Application date range"
            value={period.days}
            onChange={(event) => {
              const next = periods.find(({ days }) => days === event.target.value);
              if (next) setPeriod(next);
            }}
          >
            {periods.map(({ days, label }) => (
              <option key={days} value={days}>
                {label}
              </option>
            ))}
          </select>
          {tab === 'applications' && !!applications.data?.undated && (
            <p className="stats-meta">
              {applications.data.undated}{' '}
              {applications.data.undated === 1 ? 'application has' : 'applications have'} no
              recorded date.
              {period.days === 'all'
                ? ' Undated applications are excluded from the volume chart.'
                : ' Choose All time to include them.'}
            </p>
          )}
        </div>
      </header>
      <div className="workspace-tabs" role="group" aria-label="Report sections">
        <button
          type="button"
          aria-pressed={tab === 'applications'}
          onClick={() => setTab('applications')}
        >
          Applications
        </button>
        <button type="button" aria-pressed={tab === 'skills'} onClick={() => setTab('skills')}>
          Skills
        </button>
      </div>
      {activeQuery.isPending && (
        <p className="stats-meta" role="status">
          Loading report…
        </p>
      )}
      {activeQuery.isError && (
        <RetryAlert error={activeQuery.error.message} onRetry={() => void activeQuery.refetch()} />
      )}
      {tab === 'applications' && applications.data && (
        <ApplicationFlow key={period.days} report={applications.data} />
      )}
      {tab === 'skills' && skills.data && (
        <Skills
          key={period.days}
          report={skills.data}
          runningPeriodLabel={runningPeriodLabel}
          progress={analysisForPeriod ? progress : 0}
          error={analysisForPeriod ? analysis.error : null}
          onAnalyze={() => analysis.mutate(period)}
        />
      )}
    </div>
  );
}
