'use client';

import Link from 'next/link';
import { useRef, useState, useSyncExternalStore, useTransition, type FormEvent } from 'react';
import { Chip, toggleValue } from '../../../components/input-controls';
import { ResumeDropzone, type ResumeFile } from '../../../components/resume-dropzone';
import { api } from '../../../lib/api-client';
import type { PreviewResult } from '../../../lib/onboarding';
import { workArrangements, type ParsedResume, type WorkArrangement } from '../../../lib/types';
import { findOnboardingMatches, openMatchedRole } from './actions';
import { CountryField } from './country-field';
import { ProfilePreview } from './profile-preview';

const steps = ['welcome', 'resume', 'titles', 'country', 'arrangement', 'pay', 'results'] as const;
type Step = (typeof steps)[number];
const subscribeToHydration = () => () => {};

export function OnboardingWizard({ countries }: { countries: [string, string][] }) {
  const hydrated = useSyncExternalStore(
    subscribeToHydration,
    () => true,
    () => false,
  );
  const [step, setStep] = useState<Step>('welcome');
  const [useResume, setUseResume] = useState(false);
  const [selectedResume, setSelectedResume] = useState<ResumeFile | null>(null);
  const [profileDraft, setProfileDraft] = useState<ParsedResume | null>(null);
  const [titles, setTitles] = useState<string[]>([]);
  const [newTitle, setNewTitle] = useState('');
  const [work, setWork] = useState('');
  const [residence, setResidence] = useState('');
  const [locations, setLocations] = useState<WorkArrangement[]>([]);
  const [minimum, setMinimum] = useState(0);
  const [currency, setCurrency] = useState('USD');
  const [period, setPeriod] = useState<'annual' | 'monthly'>('annual');
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const opening = preview?.opening;
  const [error, setError] = useState('');
  const [pending, start] = useTransition();
  const heading = useRef<HTMLHeadingElement>(null);
  const path: readonly Step[] = useResume ? steps : steps.filter((item) => item !== 'resume');
  const index = path.indexOf(step);
  const questionCount = path.length - 2;
  const question = Math.min(index, questionCount);
  const hasNewTitle = !!newTitle.trim() && titles.length < 8;

  function go(next: Step) {
    const previousFocus = document.activeElement;
    setError('');
    setStep(next);
    requestAnimationFrame(() => {
      if (document.activeElement !== previousFocus && document.activeElement !== document.body)
        return;
      heading.current?.focus({ preventScroll: true });
      heading.current?.scrollIntoView({ block: 'nearest' });
    });
  }

  function addTitle() {
    const title = newTitle.trim();
    if (!title || titles.length >= 8) return;
    if (!titles.some((item) => item.toLowerCase() === title.toLowerCase()))
      setTitles([...titles, title]);
    setNewTitle('');
  }

  function choosePath(hasResume: boolean) {
    setUseResume(hasResume);
    if (!hasResume) setSelectedResume(null);
    if (!hasResume && profileDraft) {
      setProfileDraft(null);
      setTitles([]);
    }
    go(hasResume ? 'resume' : 'titles');
  }

  function readResume({ file, contentType }: ResumeFile) {
    setError('');
    start(async () => {
      try {
        const result = await api<ParsedResume>('onboarding/resume', {
          method: 'POST',
          headers: { 'Content-Type': contentType, 'X-Resume-Name': encodeURIComponent(file.name) },
          body: file,
        });
        setProfileDraft(result);
        const suggestions = new Map<string, string>();
        for (const role of result.work_history) {
          const title = role.title.trim();
          const key = title.toLowerCase();
          if (title && title.length <= 100 && !suggestions.has(key)) suggestions.set(key, title);
        }
        setTitles([...suggestions.values()].slice(0, 8));
        go('titles');
      } catch (issue) {
        setError(
          issue instanceof Error
            ? issue.message
            : 'Couldn’t build a profile from this résumé. You can start with your job titles.',
        );
      }
    });
  }

  function runSearch() {
    setError('');
    start(async () => {
      const result = await findOnboardingMatches(
        {
          titles,
          skills: work.trim() ? [work.trim()] : [],
          residence,
          work_arrangements: locations,
          salary_minimum: minimum ? minimum * (period === 'monthly' ? 12 : 1) : null,
          pay_currency: minimum ? currency : null,
          pay_period: period,
        },
        profileDraft,
      );
      if ('error' in result) setError(result.error);
      else {
        setPreview(result);
        go('results');
      }
    });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (step === 'country' && !residence) return;
    if (step === 'resume') {
      if (selectedResume) readResume(selectedResume);
    } else if (step === 'pay') runSearch();
    else {
      if (step === 'titles') addTitle();
      go(path[index + 1]);
    }
  }

  const title = {
    welcome: 'See who’s hiring for your next role',
    resume: 'Put your résumé to work',
    titles: profileDraft
      ? 'Here’s what we learned from your résumé'
      : 'What would you like to do next?',
    country: 'Where are you based?',
    arrangement: 'How do you want to work?',
    pay: 'What pay would make a move worthwhile?',
    results: opening ? 'Here’s your first match' : 'Let’s try a wider search',
  }[step];

  return (
    <>
      <nav className="onboarding-navigation" aria-label="Search setup">
        {index > 0 ? (
          <button
            type="button"
            className="quiet"
            disabled={pending}
            onClick={() => go(path[index - 1])}
          >
            ← Back
          </button>
        ) : (
          <Link href="/">← Home</Link>
        )}
        {step !== 'welcome' && (
          <span>
            {question} of {questionCount}
          </span>
        )}
      </nav>
      {step !== 'welcome' && (
        <progress
          className="onboarding-progress"
          aria-label="Search setup progress"
          value={question}
          max={questionCount}
        />
      )}
      <h1 ref={heading} tabIndex={-1}>
        {step === 'pay' && pending ? 'Looking for roles that fit…' : title}
      </h1>
      {step === 'welcome' ? (
        <>
          <p className="onboarding-intro">
            Rolewatch looks for open jobs based on the work you want, where you can do it, and the
            experience you bring.
          </p>
          <section className="onboarding-paths" aria-labelledby="onboarding-paths-title">
            <h2 id="onboarding-paths-title">How would you like to start?</h2>
            <button
              type="button"
              className="quiet"
              disabled={!hydrated}
              onClick={() => choosePath(true)}
              aria-labelledby="onboarding-has-resume"
              aria-describedby="onboarding-has-resume-detail"
            >
              <strong id="onboarding-has-resume">I have a résumé</strong>
              <span id="onboarding-has-resume-detail">
                Get a search profile built from your work history, skills, and credentials.
              </span>
            </button>
            <button
              type="button"
              className="quiet"
              disabled={!hydrated}
              onClick={() => choosePath(false)}
              aria-labelledby="onboarding-no-resume"
              aria-describedby="onboarding-no-resume-detail"
            >
              <strong id="onboarding-no-resume">I don’t have a résumé</strong>
              <span id="onboarding-no-resume-detail">
                Start matching with a job title and a few preferences.
              </span>
            </button>
          </section>
        </>
      ) : step === 'results' ? (
        opening ? (
          <form className="entry-form" action={openMatchedRole}>
            <input type="hidden" name="searchId" value={preview.search_id} />
            <article className="onboarding-opening">
              <div>
                <h2>{opening.title}</h2>
                <span>{opening.company}</span>
              </div>
              {opening.location !== 'Not disclosed' && <span>{opening.location}</span>}
              {opening.salary !== 'Not disclosed' && <span>{opening.salary}</span>}
              {opening.matched_skills.length > 0 ? (
                <p className="onboarding-match-evidence">
                  <strong>Skills from your résumé that this posting mentions</strong>
                  <span>{opening.matched_skills.join(' · ')}</span>
                </p>
              ) : opening.matched_title &&
                opening.matched_title.toLowerCase() !== opening.title.toLowerCase() ? (
                <p className="onboarding-match-evidence">
                  Matches your search for {opening.matched_title}.
                </p>
              ) : null}
            </article>
            <button type="submit">Read the full job description</button>
          </form>
        ) : (
          <div className="entry-form">
            <p>
              We didn’t find a match on the boards we checked. Try a related title to see more
              openings.
            </p>
            <button type="button" onClick={() => go('titles')}>
              Edit job titles
            </button>
          </div>
        )
      ) : (
        <form className="entry-form" onSubmit={submit} aria-busy={pending || undefined}>
          {step === 'resume' && (
            <>
              <p className="onboarding-hint" id="onboarding-resume-help">
                Start with the work you’ve already done. We’ll build your profile from your résumé
                and use your skills to help find your first match.
              </p>
              <ResumeDropzone
                selected={!!selectedResume}
                disabled={!hydrated || pending}
                describedBy={
                  error ? 'onboarding-resume-help onboarding-error' : 'onboarding-resume-help'
                }
                onSelect={(selection) => {
                  setSelectedResume(selection);
                  setError('');
                }}
                onError={(message) => {
                  setSelectedResume(null);
                  setError(message);
                }}
              />
              {selectedResume && (
                <p className="onboarding-resume-filename">{selectedResume.file.name}</p>
              )}
              <p className="onboarding-hint">
                Rolewatch sends résumé text to its AI provider to build your profile draft.{' '}
                <Link href="/privacy">Privacy notice</Link>
              </p>
            </>
          )}
          {step === 'titles' && (
            <>
              {profileDraft ? (
                <>
                  <p className="onboarding-hint">
                    We’ll use your experience to show where you fit and what each opening calls for.
                  </p>
                  <ProfilePreview profile={profileDraft} />
                </>
              ) : (
                <p className="onboarding-hint">
                  Start with a role you’d be excited to see in your inbox.
                </p>
              )}
              <div className="onboarding-title-control">
                <label htmlFor="onboarding-job-title">Job titles</label>
                {profileDraft && (
                  <p className="onboarding-hint" id="onboarding-title-help">
                    Keep the titles you’d pursue and add any others.
                  </p>
                )}
                <div className="onboarding-title-field skill-chips">
                  {titles.map((item) => (
                    <Chip
                      key={item}
                      label={item}
                      removeLabel={`Remove ${item}`}
                      onRemove={() => setTitles(titles.filter((title) => title !== item))}
                    />
                  ))}
                  <div className="onboarding-title-entry">
                    <input
                      id="onboarding-job-title"
                      aria-describedby={profileDraft ? 'onboarding-title-help' : undefined}
                      value={newTitle}
                      maxLength={100}
                      disabled={titles.length >= 8}
                      placeholder={
                        titles.length >= 8
                          ? '8 titles added'
                          : titles.length
                            ? 'Add another title'
                            : 'e.g. Data Engineer'
                      }
                      onChange={(event) => setNewTitle(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                          event.preventDefault();
                          addTitle();
                        }
                      }}
                    />
                    <button
                      type="button"
                      className="quiet"
                      aria-label="Add title"
                      onClick={addTitle}
                      disabled={!hasNewTitle}
                    >
                      Add
                    </button>
                  </div>
                </div>
              </div>
              <label>
                <span>
                  Any other details? <span className="onboarding-hint">(optional)</span>
                </span>
                <textarea
                  value={work}
                  rows={2}
                  maxLength={400}
                  onChange={(event) => setWork(event.target.value)}
                  placeholder="e.g. Focus on building data platforms"
                />
              </label>
            </>
          )}
          {step === 'country' && (
            <>
              <p className="onboarding-hint">We’ll look for employers that hire where you live.</p>
              <CountryField countries={countries} value={residence} onChange={setResidence} />
            </>
          )}
          {step === 'arrangement' && (
            <>
              <p className="onboarding-hint">
                Pick the setups that fit your day to day, or see openings for every arrangement.
              </p>
              <div className="onboarding-choices">
                {workArrangements.map(([value, label]) => (
                  <label className="onboarding-choice" key={value}>
                    <input
                      type="checkbox"
                      checked={locations.includes(value)}
                      onChange={(event) =>
                        setLocations(toggleValue(locations, value, event.target.checked))
                      }
                    />
                    {label}
                  </label>
                ))}
              </div>
            </>
          )}
          {step === 'pay' &&
            (pending ? (
              <p role="status">Checking live employer postings for the work you want.</p>
            ) : (
              <>
                <label>
                  Minimum pay
                  <input
                    type="range"
                    min={0}
                    max={period === 'monthly' ? 40000 : 400000}
                    step={period === 'monthly' ? 500 : 5000}
                    value={minimum}
                    onChange={(event) => setMinimum(Number(event.target.value))}
                    aria-valuetext={
                      minimum ? `${currency} ${minimum.toLocaleString()} ${period}` : 'No minimum'
                    }
                  />
                  <span>{minimum ? `${currency} ${minimum.toLocaleString()}` : 'No minimum'}</span>
                </label>
                <div className="onboarding-pay">
                  <label>
                    Currency
                    <select value={currency} onChange={(event) => setCurrency(event.target.value)}>
                      {Intl.supportedValuesOf('currency').map((code) => (
                        <option key={code}>{code}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Pay period
                    <select
                      value={period}
                      onChange={(event) => {
                        const next = event.target.value === 'monthly' ? 'monthly' : 'annual';
                        setPeriod(next);
                        setMinimum(0);
                      }}
                    >
                      <option value="annual">Annual</option>
                      <option value="monthly">Monthly</option>
                    </select>
                  </label>
                </div>
                <p className="onboarding-hint">
                  We’ll use your minimum when an employer lists pay and show you where pay is still
                  unknown.
                </p>
              </>
            ))}
          {error && (
            <p role="alert" className="error" id="onboarding-error">
              {error}
            </p>
          )}
          {!(step === 'pay' && pending) && (
            <button
              type="submit"
              disabled={
                !hydrated ||
                pending ||
                (step === 'resume' && !selectedResume) ||
                (step === 'titles' && !titles.length && !hasNewTitle) ||
                (step === 'country' && !residence)
              }
            >
              {step === 'resume'
                ? pending
                  ? 'Building your profile…'
                  : 'Build my profile'
                : step === 'pay'
                  ? 'Find my matches'
                  : 'Continue'}
            </button>
          )}
          {step === 'resume' && (
            <button
              type="button"
              className="quiet"
              disabled={!hydrated || pending}
              onClick={() => choosePath(false)}
            >
              Enter job titles myself
            </button>
          )}
        </form>
      )}
    </>
  );
}
