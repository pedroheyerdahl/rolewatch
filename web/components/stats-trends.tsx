import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery } from '../lib/api-client';
import { ApplicationFlow, type ApplicationReport } from './application-flow';
import { RetryAlert } from './workflow-feedback';
import { WorkspaceLink, workspaceHref } from './workspace-link';

const periods = [
  ['90', 'Last 90 days'],
  ['30', 'Last 30 days'],
  ['all', 'All time'],
] as const;
type Period = (typeof periods)[number][0];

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
  busy,
  progress,
  onAnalyze,
  error,
}: {
  report: SkillReport;
  busy: boolean;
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
            {busy
              ? 'Analyzing skills…'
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
          Add experience in <WorkspaceLink href={workspaceHref('profile')}>Profile</WorkspaceLink>{' '}
          to compare it with your applications.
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
  const [period, setPeriod] = useState<Period>('90');
  const [tab, setTab] = useState<'applications' | 'skills'>('applications');
  const [progress, setProgress] = useState(0);
  const queryClient = useQueryClient();
  const controller = useRef<AbortController>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const applications = useQuery({
    ...apiQuery<ApplicationReport>(`stats/applications?days=${period}`),
    enabled: tab === 'applications',
  });
  const skillUrl = `stats/skills?days=${period}`;
  const skillQuery = apiQuery<SkillReport>(skillUrl);
  const skills = useQuery({ ...skillQuery, enabled: tab === 'skills' });
  const analysis = useMutation({
    mutationFn: async () => {
      const request = new AbortController();
      controller.current = request;
      setProgress(0);
      try {
        let more = true;
        while (more && !request.signal.aborted) {
          const result = await api<{ saved: number; more: boolean; analysis_error?: string }>(
            skillUrl,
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
        await queryClient.invalidateQueries({ queryKey: skillQuery.queryKey });
      }
    },
  });
  const activeQuery = tab === 'applications' ? applications : skills;

  return (
    <div className="page-section">
      <header className="app-toolbar stats-toolbar">
        <h1>Stats &amp; Trends</h1>
        <select
          className="control-picker"
          aria-label="Application date range"
          value={period}
          disabled={analysis.isPending}
          onChange={(event) => {
            const next = periods.find(([value]) => value === event.target.value);
            if (!next) return;
            analysis.reset();
            setPeriod(next[0]);
          }}
        >
          {periods.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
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
        <ApplicationFlow key={period} report={applications.data} allTime={period === 'all'} />
      )}
      {tab === 'skills' && skills.data && (
        <Skills
          key={period}
          report={skills.data}
          busy={analysis.isPending}
          progress={progress}
          error={analysis.error}
          onAnalyze={() => analysis.mutate()}
        />
      )}
    </div>
  );
}
