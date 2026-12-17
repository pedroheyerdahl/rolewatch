'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import Script from 'next/script';
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { LandingLink } from '../../../components/landing-analytics';
import { TagList, toggleValue } from '../../../components/input-controls';
import { useLocale, useT } from '../../../components/locale-provider';
import { PayPreferences } from '../../../components/pay-preferences';
import {
  ResumeDropzone,
  resumeDropzoneMessages,
  type ResumeFile,
  type ResumeFileError,
} from '../../../components/resume-dropzone';
import { WorkspaceSelect } from '../../../components/workspace-select';
import type { GuestMatch } from '../../../lib/guest-preview';
import { previewMessages } from '../../../lib/preview-messages';
import { withPreviewRevision } from '../../../lib/public-site';
import { publicMessages } from '../public-messages';
import '../../../components/settings.css';
import './preview.css';

type Step =
  | 'start'
  | 'resume'
  | 'titles'
  | 'where'
  | 'work'
  | 'pay'
  | 'checking'
  | 'failed'
  | 'results'
  | 'full';
type Arrangement = 'remote' | 'hybrid' | 'onsite';
const messages = { ...previewMessages, ...resumeDropzoneMessages };
type Message = keyof typeof previewMessages | ResumeFileError;
type Answers = {
  titles: string[];
  skills: string[];
  residence: string;
  work_arrangements: Arrangement[];
  salary_minimum: number | null;
  pay_currency: string | null;
  pay_period: 'annual' | 'monthly';
};
type Turnstile = {
  render: (container: HTMLElement, options: Record<string, unknown>) => string;
  reset: (widget: string) => void;
};

const arrangements = [
  ['remote', 'Remote'],
  ['hybrid', 'Hybrid'],
  ['onsite', 'On-site'],
] as const;
const back: Partial<Record<Step, Step>> = {
  resume: 'start',
  titles: 'start',
  where: 'titles',
  work: 'where',
  pay: 'work',
  failed: 'pay',
};
const forward: Partial<Record<Step, Step>> = { titles: 'where', where: 'work', work: 'pay' };

function focusQuestion(node: HTMLHeadingElement | null) {
  node?.focus();
}

const previewStorageKey = 'rolewatch.guest-preview.v2';
const previewLifetime = 24 * 60 * 60_000;

const PreviewRevision = createContext<{
  revision?: string;
  setRevision: (revision: string | undefined) => void;
}>({ setRevision: () => {} });

export function GuestPreviewFlow({ children }: { children: ReactNode }) {
  const [revision, setRevision] = useState<string>();
  return (
    <PreviewRevision.Provider value={{ revision, setRevision }}>
      {children}
    </PreviewRevision.Provider>
  );
}

export function PreviewSignupLink({ href }: { href: string }) {
  const { revision } = useContext(PreviewRevision);
  const t = useT(publicMessages);
  return <LandingLink href={withPreviewRevision(href, revision)}>{t('Sign up')}</LandingLink>;
}

type SavedPreview = {
  step: Step;
  answers: Answers;
  matches: GuestMatch[];
  revision?: string;
  resumeRevision?: string;
  expiresAt: number;
};

type MatchReply = { status: number; matches?: GuestMatch[]; full?: boolean; revision?: string };

async function readMatches(
  response: Response | null,
  onChecked: (checked: number) => void,
): Promise<MatchReply> {
  if (response?.headers.get('content-type') !== 'application/x-ndjson' || !response.body) {
    const result = await response?.json().catch(() => null);
    return { ...result, status: response?.status ?? 502 };
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return { status: 502 };
      const lines = (pending + value).split('\n');
      pending = lines.pop() ?? '';
      for (const line of lines) {
        const update = JSON.parse(line);
        if (update.type === 'checking') onChecked(update.checked);
        if (update.type === 'result') return { ...update, full: update.status === 429 };
      }
    }
  } catch {
    return { status: 502 };
  } finally {
    await reader.cancel().catch(() => null);
    reader.releaseLock();
  }
}

export function GuestPreview({
  siteKey,
  countries,
  titleLimit,
  focusLimit,
  signupHref,
  reviewAnswers,
  signedIn,
}: {
  siteKey?: string;
  countries: Record<string, string>;
  titleLimit: number;
  focusLimit: number;
  signupHref: string;
  reviewAnswers: boolean;
  signedIn: boolean;
}) {
  const t = useT(messages);
  const router = useRouter();
  const locale = useLocale();
  const [step, setStep] = useState<Step>('start');
  const [answers, setAnswers] = useState<Answers>({
    titles: [],
    skills: [],
    residence: '',
    work_arrangements: ['remote'],
    salary_minimum: null,
    pay_currency: null,
    pay_period: 'annual',
  });
  const [resume, setResume] = useState<ResumeFile | null>(null);
  const [error, setError] = useState<Message>();
  const [pending, setPending] = useState(false);
  const [showMissing, setShowMissing] = useState(false);
  const [matches, setMatches] = useState<GuestMatch[]>([]);
  const { revision, setRevision } = useContext(PreviewRevision);
  const [resumeRevision, setResumeRevision] = useState<string>();
  const [restored, setRestored] = useState(false);
  const [checked, setChecked] = useState<number>();
  const expiresAt = useRef(0);
  const token = useRef<string | null>(null);
  const widget = useRef<string | null>(null);
  const widgetBox = useRef<HTMLDivElement>(null);
  const signupHeading = useRef<HTMLHeadingElement>(null);
  const resumeRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    const restore = requestAnimationFrame(() => {
      try {
        const saved: SavedPreview | null = JSON.parse(
          sessionStorage.getItem(previewStorageKey) ?? 'null',
        );
        if (saved && saved.expiresAt > Date.now()) {
          expiresAt.current = saved.expiresAt;
          setAnswers(saved.answers);
          setMatches(saved.matches);
          setRevision(saved.revision);
          setResumeRevision(saved.resumeRevision);
          if (reviewAnswers && saved.answers.residence) {
            setRevision(undefined);
            setStep('pay');
            setError('This preview changed. Check your answers and run it again.');
          } else {
            setStep(saved.step);
          }
        } else {
          sessionStorage.removeItem(previewStorageKey);
        }
      } catch {
        // The preview also works with browser storage disabled.
      }
      setRestored(true);
    });
    return () => cancelAnimationFrame(restore);
  }, [reviewAnswers, setRevision]);

  useEffect(() => {
    if (!restored || step === 'start' || step === 'resume') return;
    expiresAt.current ||= Date.now() + previewLifetime;
    const saved: SavedPreview = {
      step: step === 'checking' || step === 'failed' || step === 'full' ? 'pay' : step,
      answers,
      matches: step === 'results' ? matches : [],
      revision,
      resumeRevision,
      expiresAt: expiresAt.current,
    };
    try {
      sessionStorage.setItem(previewStorageKey, JSON.stringify(saved));
    } catch {
      // Storage limits should never block a search.
    }
  }, [answers, matches, restored, revision, resumeRevision, step]);

  const countryOptions = useMemo(() => {
    const names = new Intl.DisplayNames(locale, { type: 'region' });
    return [
      { value: '', label: t('Choose a country') },
      ...Object.entries(countries)
        .map(([code, name]) => ({ value: code, label: names.of(code) || name }))
        .sort((a, b) => a.label.localeCompare(b.label, locale)),
    ];
  }, [countries, locale, t]);
  const country = countryOptions.find(({ value }) => value === answers.residence)?.label ?? '';

  function go(next: Step) {
    if (resumeRequest.current) {
      resumeRequest.current.abort();
      resumeRequest.current = null;
      setPending(false);
    }
    if (next === 'titles' || next === 'resume' || next === 'start') setRevision(undefined);
    setError(undefined);
    setShowMissing(false);
    setStep(next);
  }

  /** Each step's request carries a fresh Turnstile token until the server remembers this visitor. */
  async function send(path: 'matches' | 'resume', init: RequestInit) {
    const headers = new Headers(init.headers);
    if (token.current) headers.set('x-turnstile-token', token.current);
    const response = await fetch(`/preview/${path}`, { ...init, method: 'POST', headers }).catch(
      () => null,
    );
    const turnstile = (window as { turnstile?: Turnstile }).turnstile;
    if (widget.current && turnstile) {
      token.current = null;
      turnstile.reset(widget.current);
    }
    return response;
  }

  function failure(status: number | undefined): Message {
    if (status === 429) return 'Too many tries. Try again later.';
    if (status === 403) return 'We couldn’t confirm you’re a person. Try again.';
    if (status === 409) return 'Your preview is still running.';
    if (status === 410) return 'Your preview expired.';
    if (status === 504) return 'Your preview timed out.';
    return 'We couldn’t finish your preview.';
  }

  async function readResume({ file, contentType }: ResumeFile) {
    const request = new AbortController();
    resumeRequest.current = request;
    setPending(true);
    setError(undefined);
    const response = await send('resume', {
      headers: { 'content-type': contentType, 'x-resume-name': encodeURIComponent(file.name) },
      body: file,
      signal: request.signal,
    });
    const result = await response?.json().catch(() => null);
    if (request.signal.aborted) return;
    resumeRequest.current = null;
    setPending(false);
    if (!response?.ok || !result) {
      const status = response?.status;
      if (result?.full) return go('full');
      return setError(
        status === 413
          ? 'Choose a résumé that’s 5 MB or smaller.'
          : status === 415 || status === 422
            ? 'We couldn’t read that résumé. Try another file or enter job titles yourself.'
            : failure(status),
      );
    }
    setAnswers((current) => ({
      ...current,
      titles: result.titles,
      skills: result.skills ?? [],
    }));
    setResumeRevision(result.resume_revision);
    go('titles');
    if (!result.titles.length)
      setError('We found no job titles in your résumé. Enter the ones you want.');
  }

  async function findMatches(next = answers, selectedResume = resumeRevision) {
    const selectedRevision = crypto.randomUUID();
    setRevision(selectedRevision);
    setAnswers(next);
    expiresAt.current = Date.now() + previewLifetime;
    setChecked(undefined);
    go('checking');
    const prepared = await fetch('/preview/matches', { method: 'PUT' }).catch(() => null);
    if (!prepared?.ok) {
      go('failed');
      return setError(failure(prepared?.status));
    }
    const response = await send('matches', {
      headers: { 'content-type': 'application/json', accept: 'application/x-ndjson' },
      body: JSON.stringify({
        answers: next,
        revision: selectedRevision,
        resume_revision: selectedResume || undefined,
      }),
    });
    const result = await readMatches(response, setChecked);
    if (result.status === 200 && Array.isArray(result.matches)) {
      setMatches(result.matches);
      if (reviewAnswers) {
        const url = new URL(window.location.href);
        url.searchParams.delete('review');
        window.history.replaceState(null, '', url);
      }
      return go('results');
    }
    if (result.full) return go('full');
    go('failed');
    setError(
      result.status === 412
        ? 'Upload your résumé again or continue without it.'
        : failure(result.status),
    );
  }

  async function savePreview() {
    if (!revision || pending) return;
    setPending(true);
    const result = await fetch('/preview/matches', {
      method: 'PATCH',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ revision }),
    })
      .then((response) => response.json())
      .catch(() => null);
    setPending(false);
    if (result?.claimed) {
      try {
        sessionStorage.removeItem(previewStorageKey);
      } catch {
        // Storage access is optional.
      }
      router.replace('/inbox');
    } else {
      go('pay');
      setError('This preview changed. Check your answers and run it again.');
    }
  }

  function location(match: GuestMatch) {
    const found = match.work_location;
    if (!found) return match.location;
    const mode = t(arrangements.find(([value]) => value === found.arrangement)?.[1] ?? 'Remote');
    if (found.arrangement === 'remote' && found.places.join() === 'Anywhere')
      return t('Remote anywhere');
    return `${mode} · ${found.places.join(' / ') || t('Location unclear')}`;
  }

  const resultSignupHref = withPreviewRevision(signupHref, revision);
  const signup = signedIn ? (
    <button type="button" disabled={pending || !revision} onClick={savePreview}>
      {t('Save my search preferences')}
    </button>
  ) : (
    <Link className="button-link" href={resultSignupHref} prefetch={false}>
      {t('Create a free account')}
    </Link>
  );
  const question = (heading: Message, help?: Message) => (
    <>
      <h1 id="guest-preview-question" tabIndex={-1} ref={focusQuestion}>
        {t(heading)}
      </h1>
      {help && <p>{t(help)}</p>}
    </>
  );
  // Each question step keeps Continue visible and names the answer it still needs.
  const nextStep = forward[step];
  const missing: Message | undefined =
    step === 'titles' && !answers.titles.length
      ? 'Add at least one job title to continue.'
      : step === 'where' && !answers.residence
        ? 'Choose the country where you live to continue.'
        : undefined;
  // One alert slot: a failed request, or the answer Continue still needs.
  const problem = error ?? (showMissing ? missing : undefined);
  function next() {
    if (missing) return setShowMissing(true);
    if (nextStep) go(nextStep);
  }

  return (
    <div className="guest-preview">
      {siteKey && (
        <Script
          src="https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit"
          onReady={() => {
            const turnstile = (window as { turnstile?: Turnstile }).turnstile;
            if (!turnstile || !widgetBox.current || widget.current) return;
            widget.current = turnstile.render(widgetBox.current, {
              sitekey: siteKey,
              appearance: 'interaction-only',
              callback: (value: string) => (token.current = value),
              'expired-callback': () => (token.current = null),
            });
          }}
        />
      )}
      {back[step] && (
        <button type="button" className="quiet guest-back" onClick={() => go(back[step]!)}>
          ← {t('Back')}
        </button>
      )}

      {step === 'start' && (
        <section>
          {question(
            'See today’s best jobs for you',
            'We check every open job in our index against your answers and show you the best fits.',
          )}
          <div className="guest-choices">
            <button type="button" className="guest-choice" onClick={() => go('resume')}>
              <strong>{t('Start from my résumé')}</strong>
              <span>{t('We suggest job titles and skills. PDF or Word, up to 5 MB.')}</span>
            </button>
            <button type="button" className="guest-choice" onClick={() => go('titles')}>
              <strong>{t('Start with job titles')}</strong>
              <span>{t('Tell us the roles you want. Takes about a minute.')}</span>
            </button>
          </div>
        </section>
      )}

      {step === 'resume' && (
        <section>
          {question(
            'Put your résumé to work',
            'We suggest job titles and skills from your résumé. You can edit them next.',
          )}
          <ResumeDropzone
            disabled={pending}
            selected={!!resume}
            describedBy="guest-resume-help"
            onSelect={(selection) => {
              setError(undefined);
              setResume(selection);
            }}
            onError={setError}
          />
          {resume && <p className="guest-file">{resume.file.name}</p>}
          <p id="guest-resume-help" className="field-help">
            {t('Rolewatch sends the text to its AI provider to read it.')}{' '}
            <Link href="/privacy" prefetch={false} target="_blank" rel="noreferrer">
              {t('Privacy notice')}
              <span className="sr-only"> {t('(opens in a new tab)')}</span>
            </Link>
          </p>
          <div className="guest-actions">
            <button
              type="button"
              disabled={!resume || pending}
              aria-busy={pending || undefined}
              onClick={() => resume && readResume(resume)}
            >
              {pending ? t('Reading your résumé…') : t('Read my résumé')}
            </button>
            <button type="button" className="quiet" onClick={() => go('titles')}>
              {t('Enter job titles myself')}
            </button>
          </div>
        </section>
      )}

      {step === 'titles' && (
        <section>
          {question('What kind of work are you looking for?')}
          <fieldset className="guest-field">
            <legend>{t('Job titles')}</legend>
            <TagList
              values={answers.titles}
              maxItems={titleLimit}
              onChange={(titles) => setAnswers((current) => ({ ...current, titles }))}
              inputLabel={t('Add a job title')}
              removeLabel={(value) => t('Remove {value}', { value })}
            />
            {answers.titles.length >= titleLimit && (
              <p className="field-help">{t('Remove a job title to add another.')}</p>
            )}
          </fieldset>
          <fieldset className="guest-field">
            <legend>{t('Skills or focus')}</legend>
            <TagList
              values={answers.skills}
              maxItems={focusLimit}
              maxLength={2000}
              onChange={(skills) => setAnswers((current) => ({ ...current, skills }))}
              inputLabel={t('Add a skill or focus area')}
              removeLabel={(value) => t('Remove {value}', { value })}
            />
            <p className="field-help">
              {answers.skills.length >= focusLimit
                ? t('Remove a skill or focus area to add another.')
                : t('Optional. Helps rank close matches.')}
            </p>
          </fieldset>
        </section>
      )}

      {step === 'where' && (
        <section>
          {question('Where are you based?', 'We only show jobs that can hire where you live.')}
          <WorkspaceSelect
            className="guest-field guest-country"
            label={t('Country')}
            value={answers.residence}
            options={countryOptions}
            onChange={(residence) => setAnswers({ ...answers, residence })}
          />
        </section>
      )}

      {step === 'work' && (
        <section>
          {question('How do you want to work?', 'Select all that apply.')}
          <fieldset className="guest-field guest-modes" aria-labelledby="guest-preview-question">
            {arrangements.map(([value, label]) => (
              <label className="check-option" key={value}>
                <input
                  type="checkbox"
                  checked={answers.work_arrangements.includes(value)}
                  onChange={(event) =>
                    setAnswers({
                      ...answers,
                      work_arrangements: toggleValue(
                        answers.work_arrangements,
                        value,
                        event.target.checked,
                      ),
                    })
                  }
                />
                {t(label)}
              </label>
            ))}
          </fieldset>
        </section>
      )}

      {step === 'pay' && (
        <section>
          {question(
            'What pay would make a move worthwhile?',
            'Optional. Jobs that publish pay below this are left out. Jobs without published pay stay in.',
          )}
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void findMatches();
            }}
          >
            <PayPreferences criteria={answers} onChange={setAnswers} saving={false} />
            <div className="guest-actions">
              <button type="submit">{t('Show my matches')}</button>
            </div>
          </form>
        </section>
      )}

      {nextStep && (
        <div className="guest-actions">
          <button type="button" onClick={next}>
            {t('Continue')}
          </button>
        </div>
      )}

      {step === 'checking' && (
        <section>
          <div className="guest-loading progress-spinner">
            {question('Finding your best matches…')}
          </div>
          <p role="status">
            {checked === undefined
              ? t('Searching open jobs…')
              : checked === 0
                ? t('Checking the first openings against your answers…')
                : t('Openings checked so far: {count}', { count: String(checked) })}
          </p>
        </section>
      )}

      {step === 'failed' && (
        <section>
          {question(error ?? 'We couldn’t finish your preview.', 'Your answers are still here.')}
          <div className="guest-actions">
            {error === 'Upload your résumé again or continue without it.' ? (
              <>
                <button type="button" onClick={() => go('resume')}>
                  {t('Read my résumé')}
                </button>
                <button
                  type="button"
                  className="quiet"
                  onClick={() => {
                    setResumeRevision(undefined);
                    void findMatches(answers, '');
                  }}
                >
                  {t('Continue without my résumé')}
                </button>
              </>
            ) : (
              <>
                <button type="button" onClick={() => findMatches()}>
                  {t('Try again')}
                </button>
                {!signedIn && revision && signup}
              </>
            )}
          </div>
        </section>
      )}

      {step === 'results' && matches.length > 0 && (
        <section>
          {question('Your best matches today')}
          <ol className="guest-matches" role="list">
            {matches.map((match, index) => (
              <li key={index}>
                <h2>
                  <button
                    type="button"
                    className="guest-match-title"
                    aria-label={t('Open {title} after you sign up', { title: match.title })}
                    onClick={() => signupHeading.current?.focus()}
                  >
                    {match.title}
                  </button>
                </h2>
                <p className="guest-match-company">{match.company}</p>
                <p className="guest-match-facts">
                  {[location(match), match.salary].filter(Boolean).join(' · ')}
                </p>
                {match.fit_reason && (
                  <p className="guest-match-fit">
                    <strong>
                      {t(match.relationship === 'adjacent' ? 'Adjacent role' : 'Why it fits')}
                    </strong>{' '}
                    {match.fit_reason}
                  </p>
                )}
                {match.needs_review && (
                  <p className="guest-match-flag">
                    <strong>{t('Check location')}</strong>{' '}
                    {t(
                      '{company} doesn’t say clearly where it hires. We kept it and flagged it so you can check.',
                      { company: match.company },
                    )}
                  </p>
                )}
              </li>
            ))}
          </ol>
          <aside className="guest-signup" aria-labelledby="guest-signup-heading">
            <h2 id="guest-signup-heading" tabIndex={-1} ref={signupHeading}>
              {t('See all your matches and be first to know about new jobs')}
            </h2>
            <p>
              {t(
                'Create a free account to open these postings, save your preferences and track applications. Your answers carry over.',
              )}
            </p>
            <div className="guest-actions">
              {signup}
              <button type="button" className="quiet" onClick={() => go('titles')}>
                {t('Change my answers')}
              </button>
            </div>
          </aside>
        </section>
      )}

      {step === 'results' && matches.length === 0 && (
        <section>
          {question('Nothing fits closely yet')}
          <p>
            {t(
              'We didn’t find a close match for these titles in {country}. A related title or more work setups may help.',
              { country },
            )}
          </p>
          <div className="guest-actions">
            <button type="button" onClick={() => go('titles')}>
              {t('Edit job titles')}
            </button>
            {answers.work_arrangements.length > 0 && answers.work_arrangements.length < 3 && (
              <button
                type="button"
                className="quiet"
                onClick={() =>
                  findMatches({ ...answers, work_arrangements: ['remote', 'hybrid', 'onsite'] })
                }
              >
                {t('Add hybrid and on-site')}
              </button>
            )}
          </div>
          {signedIn ? (
            <div className="guest-actions">{signup}</div>
          ) : (
            <p>
              <Link href={resultSignupHref} prefetch={false}>
                {t('Or create an account and we’ll tell you when a match arrives.')}
              </Link>
            </p>
          )}
        </section>
      )}

      {step === 'full' && (
        <section>
          {question(
            'Previews are full for today',
            'We cap free previews each day to keep Rolewatch free. Create an account and we’ll match your answers against every open job in the next refresh.',
          )}
          <div className="guest-actions">{signup}</div>
          <p>{t('Or come back tomorrow to try the preview again.')}</p>
        </section>
      )}

      {problem && step !== 'failed' && (
        <p className="error" role="alert">
          {t(problem)}
        </p>
      )}
      <div ref={widgetBox} className="guest-turnstile" />
    </div>
  );
}
