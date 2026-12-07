'use client';
import { useT, useTranslateText } from './locale-provider';
import { apiMessages } from '../lib/api-messages';
import { settingsMessages } from '../lib/settings-messages';

import { useState } from 'react';
import type { ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, send } from '../lib/api-client';
import Link from 'next/link';
import { Chip, TagInput } from './input-controls';
import { ApiErrorText, RetryAlert, SavedNotice } from './workflow-feedback';
import { ProfileCredentials, WorkHistory, workHistoryForSave } from './profile-records';
import type { Fact, Profile } from '../lib/types';
import { ResumeImport, type ResumeAction, type ResumeReview } from './resume-import';

type ProfileAction = 'profile' | 'skills' | 'missing' | ResumeAction;

const editableFact = (fact: Fact) =>
  !fact.id.startsWith('work-') && !fact.id.startsWith('credential-');
function SkillForm({
  label,
  buttonLabel,
  value,
  onChange,
  onSubmit,
  error,
  errorId,
  busy,
  adding,
  dirty,
  placeholder,
  children,
}: {
  label: string;
  buttonLabel: string;
  value: string;
  onChange: (value: string) => void;
  onSubmit: (value: string) => void;
  error?: string;
  errorId: string;
  busy: boolean;
  adding: boolean;
  dirty: boolean;
  placeholder?: string;
  children?: ReactNode;
}) {
  const t = useT(settingsMessages);
  const name = value.trim();
  return (
    <form
      data-pending-action={(busy && !dirty && !!name) || undefined}
      onSubmit={(event) => {
        event.preventDefault();
        if (name && !busy && !dirty) onSubmit(name);
      }}
    >
      <label>
        {label}{' '}
        <input
          aria-describedby={error ? errorId : undefined}
          value={value}
          readOnly={busy}
          maxLength={100}
          onChange={(event) => onChange(event.target.value)}
          placeholder={placeholder}
        />
      </label>
      <button
        className="skill-submit"
        type="submit"
        disabled={busy || dirty || !name}
        aria-busy={adding || undefined}
      >
        <span aria-hidden={adding}>{buttonLabel}</span>
        <span aria-hidden={!adding}>{t('Adding…')}</span>
      </button>
      {error && (
        <div id={errorId} className="error" role="alert">
          <ApiErrorText message={error} />
        </div>
      )}
      {children}
    </form>
  );
}

export function ProfileEditor({
  guidedSetup = false,
  active,
}: {
  guidedSetup?: boolean;
  active: boolean;
}) {
  const t = useT(settingsMessages);
  const apiText = useTranslateText(apiMessages);
  const queryClient = useQueryClient();
  const profileQuery = useQuery({
    ...apiQuery<Profile>('profile'),
    enabled: active,
    subscribed: active,
  });
  const [draft, setDraft] = useState<Profile | null>(null);
  const profile = draft ?? profileQuery.data;
  const dirty = draft !== null;
  const [skill, setSkill] = useState('');
  const [missingSkill, setMissingSkill] = useState('');
  const [preview, setPreview] = useState<ResumeReview | null>(null);
  const [inputError, setInputError] = useState<{
    section: 'skills' | 'missing';
    text: keyof typeof settingsMessages;
  } | null>(null);

  const {
    mutate: runAction,
    reset: resetAction,
    isPending: busy,
    error: actionError,
    variables: action,
    isSuccess,
  } = useMutation({
    mutationFn: ({
      perform,
    }: {
      section: ProfileAction;
      clearSkillInput?: () => void;
      removedSkill?: string;
      perform: () => Promise<void>;
    }) => perform(),
    onMutate: () => setInputError(null),
    onSuccess: (_, action) => action.clearSkillInput?.(),
  });
  const sectionError = (section: ProfileAction) =>
    (inputError?.section === section ? t(inputError.text) : undefined) ||
    (action?.section === section && actionError ? apiText(actionError.message) : undefined);
  const profileError = profileQuery.error?.message;
  const savedSection = isSuccess && action?.section;
  const addingSection = busy && action?.clearSkillInput && action.section;
  const lockSkills = busy && !dirty;
  function skillRemovalPending(section: 'skills' | 'missing', key: string) {
    return lockSkills && action?.section === section && action.removedSkill === key;
  }
  const savedMessage = t('Profile saved.');

  async function applySaved(saved: Profile) {
    await queryClient.cancelQueries({ queryKey: ['profile'] });
    queryClient.setQueryData(['profile'], saved);
    setDraft(null);
    await queryClient.invalidateQueries({ queryKey: ['run-latest', 'onboarding'] });
  }

  function save({
    facts,
    missingSkills,
    clearSkillInput,
    removedSkill,
    section = 'profile',
  }: {
    facts: Fact[];
    missingSkills?: string[];
    clearSkillInput?: () => void;
    removedSkill?: string;
    section?: 'profile' | 'skills' | 'missing';
  }) {
    runAction({
      section,
      clearSkillInput,
      removedSkill,
      perform: async () => {
        const saved = await send<Profile>('profile', 'PUT', {
          facts: facts.filter(editableFact),
          revision: profile?.revision,
          languages: profile?.languages,
          missing_skills: missingSkills ?? profile?.missing_skills ?? [],
          work_history: workHistoryForSave(profile?.work_history),
          education: profile?.education,
          certifications: profile?.certifications,
        });
        await applySaved(saved);
      },
    });
  }
  if (!profile)
    return (
      <section className="page-section">
        {profileError ? (
          <RetryAlert error={profileError} onRetry={() => void profileQuery.refetch()} />
        ) : (
          <p role="status">{t('Loading profile…')}</p>
        )}
      </section>
    );
  const continueSetup = guidedSetup && !dirty && profile.facts.length > 0 && (
    <Link
      className="button-link"
      href="/settings/search-preferences?onboarding=1"
      onNavigate={() => window.scrollTo(0, 0)}
    >
      {t('Review search preferences')}
    </Link>
  );
  const resumeAction =
    action?.section === 'resume-save' || action?.section === 'resume-preview'
      ? action.section
      : undefined;
  const skills = profile.facts
    .filter((fact) => fact.id.startsWith('skill-'))
    .map(({ id, text }) => ({ id, name: text.slice('Skill: '.length) }));
  const missingSkills = profile.missing_skills ?? [];
  const screeningNotes = profile.facts.filter(
    (fact) => editableFact(fact) && !fact.id.startsWith('skill-'),
  );
  function editProfile(change: Partial<Profile>) {
    resetAction();
    setDraft((current) => {
      const base = current ?? profile;
      return base ? { ...base, ...change } : null;
    });
  }
  return (
    <section className="page-section profile-page">
      {profileError && (
        <div className="error" role="alert">
          <ApiErrorText message={profileError} />
        </div>
      )}
      {!preview && (
        <p className="field-help">
          {t(
            'For AI screening, Rolewatch sends your saved profile and job postings to its AI service to assess job fit.',
          )}
        </p>
      )}
      <ResumeImport
        active={active}
        profile={profile}
        preview={preview}
        onPreviewChange={setPreview}
        busy={busy}
        dirty={dirty}
        guidedSetup={guidedSetup}
        action={resumeAction}
        error={resumeAction ? actionError?.message : undefined}
        imported={savedSection === 'resume-save'}
        continueSetup={
          savedSection === 'skills' || savedSection === 'profile' ? null : continueSetup
        }
        resetAction={resetAction}
        runAction={runAction}
        onImported={applySaved}
      />
      <div hidden={preview !== null}>
        <section className="manual-facts">
          <h2 id="profile-skills" tabIndex={-1}>
            {t('Skills you have')}
          </h2>
          {skills.length ? (
            <ul className="skill-chips" role="list" data-pending-action={lockSkills || undefined}>
              {skills.map((item) => (
                <Chip
                  listItem
                  key={item.id}
                  label={item.name}
                  removeLabel={t('Remove {name}', { name: item.name })}
                  disabled={busy || dirty}
                  busy={skillRemovalPending('skills', item.id)}
                  onRemove={() =>
                    save({
                      facts: profile.facts.filter((fact) => fact.id !== item.id),
                      section: 'skills',
                      removedSkill: item.id,
                    })
                  }
                />
              ))}
            </ul>
          ) : (
            <p>{t('No skills added yet.')}</p>
          )}
          <SkillForm
            label={t('Add a skill')}
            buttonLabel={t('Add skill')}
            value={skill}
            busy={busy}
            adding={addingSection === 'skills'}
            dirty={dirty}
            placeholder={t('e.g. Python')}
            error={sectionError('skills')}
            errorId="skills-error"
            onChange={(value) => {
              setSkill(value);
              setInputError(null);
              if (!busy) resetAction();
            }}
            onSubmit={(name) => {
              if (skills.some((item) => item.name.toLowerCase() === name.toLowerCase())) {
                setInputError({ section: 'skills', text: 'That skill is already saved.' });
                return;
              }
              save({
                facts: [
                  ...profile.facts,
                  { id: `skill-manual-${crypto.randomUUID()}`, text: `Skill: ${name}` },
                ],
                clearSkillInput: () => setSkill(''),
                section: 'skills',
              });
            }}
          >
            {savedSection === 'skills' && (
              <>
                <p className="notice" role="status">
                  {savedMessage}
                </p>
                {continueSetup}
              </>
            )}
          </SkillForm>
        </section>
        <section className="manual-facts">
          <h2>{t('Skills you don’t have')}</h2>
          <p>{t('Rolewatch can screen out a job if it requires a skill you list here.')}</p>
          <SkillForm
            label={t('Add a missing skill')}
            buttonLabel={t('Add missing skill')}
            value={missingSkill}
            busy={busy}
            adding={addingSection === 'missing'}
            dirty={dirty}
            error={sectionError('missing')}
            errorId="missing-skill-error"
            onChange={(value) => {
              setMissingSkill(value);
              setInputError(null);
              if (!busy) resetAction();
            }}
            onSubmit={(name) => {
              if (skills.some((item) => item.name.toLowerCase() === name.toLowerCase())) {
                setInputError({
                  section: 'missing',
                  text: 'This skill is already listed under Skills you have.',
                });
                return;
              }
              if (missingSkills.some((item) => item.toLowerCase() === name.toLowerCase())) {
                setInputError({
                  section: 'missing',
                  text: 'That missing skill is already saved.',
                });
                return;
              }
              save({
                facts: profile.facts,
                missingSkills: [...missingSkills, name],
                clearSkillInput: () => setMissingSkill(''),
                section: 'missing',
              });
            }}
          >
            {savedSection === 'missing' && (
              <p className="notice" role="status">
                {savedMessage}
              </p>
            )}
          </SkillForm>
          {missingSkills.length > 0 && (
            <ul className="skill-chips" role="list" data-pending-action={lockSkills || undefined}>
              {missingSkills.map((item) => (
                <Chip
                  listItem
                  key={item}
                  label={item}
                  removeLabel={t('Remove missing skill {name}', { name: item })}
                  disabled={busy || dirty}
                  busy={skillRemovalPending('missing', item)}
                  onRemove={() =>
                    save({
                      facts: profile.facts,
                      missingSkills: missingSkills.filter((skill) => skill !== item),
                      section: 'missing',
                      removedSkill: item,
                    })
                  }
                />
              ))}
            </ul>
          )}
        </section>
        <form
          className="profile-editor-form"
          onSubmit={(event) => {
            event.preventDefault();
            save({ facts: profile.facts });
          }}
        >
          <fieldset
            className="form-controls"
            disabled={busy}
            data-pending-action={busy || undefined}
          >
            {active && !preview && (
              <WorkHistory
                roles={profile.work_history ?? []}
                onChange={(work_history) => editProfile({ work_history })}
              />
            )}
            <ProfileCredentials
              type="education"
              records={profile.education ?? []}
              onChange={(education) => editProfile({ education })}
            />
            <ProfileCredentials
              type="certifications"
              records={profile.certifications ?? []}
              onChange={(certifications) => editProfile({ certifications })}
            />
            <h3>{t('Languages')}</h3>
            <div className="input-chips">
              {profile.languages.map((value) => (
                <Chip
                  key={value}
                  label={value}
                  removeLabel={t('Remove language {name}', { name: value })}
                  onRemove={() =>
                    editProfile({ languages: profile.languages.filter((item) => item !== value) })
                  }
                />
              ))}
            </div>
            <TagInput
              values={profile.languages}
              onChange={(languages) => editProfile({ languages })}
              inputLabel={t('Add a language')}
              buttonLabel={t('Add language')}
              buttonClassName="quiet"
              maxLength={100}
              clearOnDuplicate={false}
              normalize={(value) => value.toLowerCase()}
            />
            {screeningNotes.length > 0 && (
              <details
                className="profile-record older-screening-notes"
                onInvalid={(event) => {
                  event.currentTarget.open = true;
                }}
              >
                <summary>{t('Screening notes')}</summary>
                <p className="field-help">
                  {t(
                    'Rolewatch uses these notes to assess jobs. Edit or remove them as your experience changes.',
                  )}
                </p>
                {screeningNotes.map((note, index) => (
                  <div key={note.id}>
                    <label>
                      {t('Screening note {number}', { number: index + 1 })}
                      <textarea
                        value={note.text}
                        rows={3}
                        required
                        minLength={5}
                        maxLength={2000}
                        onChange={(event) =>
                          editProfile({
                            facts: profile.facts.map((fact) =>
                              fact.id === note.id ? { ...fact, text: event.target.value } : fact,
                            ),
                          })
                        }
                      />
                    </label>
                    <button
                      type="button"
                      className="quiet"
                      aria-label={t('Remove screening note {number}', { number: index + 1 })}
                      onClick={() =>
                        editProfile({ facts: profile.facts.filter((fact) => fact.id !== note.id) })
                      }
                    >
                      {t('Remove note')}
                    </button>
                  </div>
                ))}
              </details>
            )}
            <button type="submit" aria-busy={(busy && action?.section === 'profile') || undefined}>
              {busy && action?.section === 'profile' ? t('Saving…') : t('Save profile')}
            </button>
            {sectionError('profile') && (
              <div className="error" role="alert">
                {sectionError('profile')}
              </div>
            )}
            {savedSection === 'profile' && (
              <>
                <SavedNotice>{savedMessage}</SavedNotice>
                {continueSetup}
              </>
            )}
          </fieldset>
        </form>
      </div>
    </section>
  );
}
