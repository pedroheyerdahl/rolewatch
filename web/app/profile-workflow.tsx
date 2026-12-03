'use client';

import { useCallback, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery, send } from './api-client';
import { WorkspaceLink } from './workspace-link';
import { WorkspaceIcon } from './workspace-icon';
import { ProfileCredentials, ResumeQuotes, WorkHistory } from './profile-records';
import type { Fact, ParsedResume, Profile, WorkRole } from './types';

type ProfileAction = 'profile' | 'resume-preview' | 'resume-save' | 'skills' | 'missing';
type ResumeReview = ParsedResume & { suggestedSkills: string[] };

const editableFact = (fact: Fact) =>
  !fact.id.startsWith('work-') && !fact.id.startsWith('credential-');
const resumeTypes = new Map([
  ['pdf', 'application/pdf'],
  ['docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  ['txt', 'text/plain'],
]);
const resumeAccept = Array.from(resumeTypes, ([extension, mime]) => `.${extension},${mime}`).join(
  ',',
);
const resumeSteps = ['Choose a file', 'Autofill profile', 'Review and save'];

function workHistoryForSave(roles: WorkRole[] | undefined) {
  return roles?.map((role) => ({
    ...role,
    responsibilities: role.responsibilities.map((value) => value.trim()).filter(Boolean),
  }));
}

function ProfileChip({
  label,
  removeLabel,
  onRemove,
  disabled,
}: {
  label: string;
  removeLabel: string;
  onRemove: () => void;
  disabled?: boolean;
}) {
  return (
    <li>
      {label}
      <button type="button" disabled={disabled} aria-label={removeLabel} onClick={onRemove}>
        ×
      </button>
    </li>
  );
}

export function ProfileEditor({
  guidedSetup = false,
  active,
}: {
  guidedSetup?: boolean;
  active: boolean;
}) {
  const queryClient = useQueryClient();
  const profileQuery = useQuery({
    ...apiQuery<Profile>('profile'),
    enabled: active,
    subscribed: active,
  });
  const [selectedResume, setSelectedResume] = useState<{ file: File; contentType: string } | null>(
    null,
  );
  const [draggingResume, setDraggingResume] = useState(false);
  const [preview, setPreview] = useState<ResumeReview | null>(null);
  const resumeHeading = useRef<HTMLHeadingElement>(null);
  const focusReview = useCallback((heading: HTMLHeadingElement | null) => heading?.focus(), []);
  const [draft, setDraft] = useState<Profile | null>(null);
  const profile = draft ?? profileQuery.data;
  const dirty = draft !== null;
  const [language, setLanguage] = useState('');
  const [skill, setSkill] = useState('');
  const [missingSkill, setMissingSkill] = useState('');
  const [message, setMessage] = useState('');
  const [inputError, setInputError] = useState<{
    section: 'resume-preview' | 'skills' | 'missing';
    text: string;
  } | null>(null);

  const {
    mutate: runAction,
    reset: resetAction,
    isPending: busy,
    error: actionError,
    variables: action,
  } = useMutation({
    mutationFn: ({ perform }: { section: ProfileAction; perform: () => Promise<void> }) =>
      perform(),
    onMutate: () => {
      setInputError(null);
      setMessage('');
    },
  });
  const resumeDisabled = busy || dirty;
  const resumeStep = preview ? 2 : selectedResume ? 1 : 0;
  const chooseResumeLabel = selectedResume ? 'Choose another résumé' : 'Choose résumé';
  const sectionError = (section: ProfileAction) =>
    (inputError?.section === section ? inputError.text : undefined) ||
    (action?.section === section ? actionError?.message : undefined);
  const resumeError = sectionError(preview ? 'resume-save' : 'resume-preview');
  const resumeUploadDescription = resumeError
    ? 'resume-upload-help resume-preview-error'
    : 'resume-upload-help';
  const profileError = profileQuery.error?.message;

  async function applySaved(saved: Profile, notice: string) {
    await queryClient.cancelQueries({ queryKey: ['profile'] });
    queryClient.setQueryData(['profile'], saved);
    setDraft(null);
    setMessage(notice);
    await queryClient.invalidateQueries({ queryKey: ['run-latest', 'onboarding'] });
  }

  function save(
    facts: Fact[],
    missingSkills?: string[],
    onSuccess?: () => void,
    section: 'profile' | 'skills' | 'missing' = 'profile',
  ) {
    runAction({
      section,
      perform: async () => {
        const saved = await send<Profile>('profile', 'PUT', {
          facts: facts.filter(editableFact),
          languages: profile?.languages,
          missing_skills: missingSkills ?? profile?.missing_skills ?? [],
          work_history: workHistoryForSave(profile?.work_history),
          education: profile?.education,
          certifications: profile?.certifications,
        });
        await applySaved(saved, 'Profile saved.');
        onSuccess?.();
      },
    });
  }
  function chooseResume(files: FileList) {
    const file = files[0];
    if (resumeDisabled || !file) return;
    resetAction();
    setMessage('');
    setInputError(null);
    const dot = file.name.lastIndexOf('.');
    const contentType =
      dot >= 0 ? resumeTypes.get(file.name.slice(dot + 1).toLowerCase()) : undefined;
    if (files.length > 1 || !contentType) {
      setInputError({ section: 'resume-preview', text: 'Choose one PDF, DOCX, or TXT file.' });
      return;
    }
    setSelectedResume({ file, contentType });
  }
  async function previewFile({ file, contentType }: NonNullable<typeof selectedResume>) {
    const result = await api<ParsedResume>('profile/resume/preview', {
      method: 'POST',
      headers: { 'Content-Type': contentType, 'X-Resume-Name': encodeURIComponent(file.name) },
      body: file,
    });
    if (
      ![
        result.skills,
        result.languages,
        result.work_history,
        result.education,
        result.certifications,
        result.unassigned_candidates,
      ].some((values) => values?.length)
    )
      throw new Error(
        'No profile details were found. Try a different file or add your experience manually.',
      );
    setPreview({ ...result, suggestedSkills: result.skills });
  }
  async function saveImport(result: ResumeReview) {
    const {
      filename,
      skills,
      suggestedSkills,
      languages: spokenLanguages,
      work_history,
      work_source_quotes,
      education,
      certifications,
      unassigned_candidates,
    } = result;
    const saved = await send<Profile>('profile/resume', 'PUT', {
      filename,
      languages: spokenLanguages,
      skills: skills.length ? skills : undefined,
      dismissed_skills: !skills.length && suggestedSkills.length ? suggestedSkills : undefined,
      work_history: workHistoryForSave(work_history),
      work_source_quotes,
      education,
      certifications,
      candidates: unassigned_candidates,
    });
    await applySaved(saved, 'Résumé imported.');
    setSelectedResume(null);
    setPreview(null);
    resumeHeading.current?.focus();
  }
  function addLanguage() {
    const value = language.trim().toLowerCase();
    if (!value || !profile || profile.languages.includes(value)) return;
    editProfile({ languages: [...profile.languages, value] });
    setLanguage('');
  }
  if (!profile)
    return (
      <section className="page-section">
        {profileError ? (
          <div className="error" role="alert">
            {profileError}
            <button type="button" className="quiet" onClick={() => void profileQuery.refetch()}>
              Retry
            </button>
          </div>
        ) : (
          <p role="status">Loading profile…</p>
        )}
      </section>
    );
  const continueSetup = guidedSetup && !dirty && profile.facts.length > 0 && (
    <WorkspaceLink
      className="button-link"
      href="/app?view=criteria&onboarding=1"
      onNavigate={() => window.scrollTo(0, 0)}
    >
      Review search preferences
    </WorkspaceLink>
  );
  const manualSaveMessage =
    message && (action?.section === 'skills' || action?.section === 'profile');
  const showGuidedNext = continueSetup && !selectedResume && !manualSaveMessage;
  const skills = profile.facts
    .filter((fact) => fact.id.startsWith('skill-'))
    .map(({ id, text }) => ({ id, name: text.slice('Skill: '.length) }));
  const missingSkills = profile.missing_skills ?? [];
  const experience = profile.facts.filter(
    (fact) => editableFact(fact) && !fact.id.startsWith('skill-'),
  );
  function editProfile(change: Partial<Profile>) {
    resetAction();
    setMessage('');
    setDraft((current) => {
      const base = current ?? profile;
      return base ? { ...base, ...change } : null;
    });
  }
  return (
    <section className="page-section profile-page">
      {profileError && (
        <div className="error" role="alert">
          {profileError}
        </div>
      )}
      {!preview && (
        <p className="field-help">
          For AI screening, Rolewatch sends your saved profile and job postings to its AI service to
          assess job fit.
        </p>
      )}
      <section className="resume-import" aria-labelledby="resume-heading">
        <h2 id="resume-heading" ref={resumeHeading} tabIndex={-1}>
          Résumé
        </h2>
        {!preview && message && action?.section === 'resume-save' && (
          <div className="notice save-feedback" role="status">
            <span className="feedback-check">
              <WorkspaceIcon name="check" />
            </span>
            {message}
          </div>
        )}
        {showGuidedNext ? (
          continueSetup
        ) : (
          <ol className="resume-steps" role="list" aria-label="Résumé autofill steps">
            {resumeSteps.map((step, index) => (
              <li
                key={step}
                data-complete={index < resumeStep}
                aria-current={index === resumeStep ? 'step' : undefined}
              >
                {step}
              </li>
            ))}
          </ol>
        )}
        {preview ? (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              runAction({ section: 'resume-save', perform: () => saveImport(preview) });
            }}
          >
            <header className="resume-review-header">
              <div>
                <h3 ref={focusReview} tabIndex={-1}>
                  Review profile draft
                </h3>
                <p className="resume-filename">{preview.filename}</p>
                <p>
                  Check that the draft reflects your experience. Open{' '}
                  <strong>Original résumé wording</strong> where available to compare it with the
                  draft.
                </p>
                {profile.resume && <p>Saving can update previously imported details.</p>}
              </div>
              <div className="resume-actions">
                <button
                  type="button"
                  className="quiet"
                  disabled={busy}
                  onClick={() => {
                    resetAction();
                    setPreview(null);
                    resumeHeading.current?.focus();
                  }}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  aria-describedby={resumeError ? 'resume-save-error' : undefined}
                >
                  Save to profile
                </button>
              </div>
            </header>
            {busy && action?.section === 'resume-save' && (
              <p className="resume-progress" role="status">
                Saving résumé details to your profile…
              </p>
            )}
            {resumeError && (
              <div id="resume-save-error" className="error" role="alert">
                {resumeError}
              </div>
            )}
            <fieldset className="form-controls" disabled={busy}>
              {(
                [
                  ['skills', 'Skills', 'skill'],
                  ['languages', 'Languages', 'language'],
                ] as const
              ).map(([field, label, term]) => {
                const items = preview[field];
                return (
                  <div key={field}>
                    <h3>{label}</h3>
                    {items.length ? (
                      <ul className="skill-chips" role="list">
                        {items.map((item) => (
                          <ProfileChip
                            key={item}
                            label={item}
                            removeLabel={`Remove suggested ${term} ${item}`}
                            onRemove={() =>
                              setPreview({
                                ...preview,
                                [field]: items.filter((value) => value !== item),
                              })
                            }
                          />
                        ))}
                      </ul>
                    ) : (
                      <p>No {field} suggested.</p>
                    )}
                  </div>
                );
              })}
              <WorkHistory
                roles={preview.work_history}
                sourceQuotes={preview.work_source_quotes}
                onChange={(work_history) => setPreview({ ...preview, work_history })}
              />
              <ProfileCredentials
                type="education"
                records={preview.education}
                onChange={(education) => setPreview({ ...preview, education })}
              />
              <ProfileCredentials
                type="certifications"
                records={preview.certifications}
                onChange={(certifications) => setPreview({ ...preview, certifications })}
              />
              {preview.unassigned_candidates.length > 0 && (
                <details className="resume-changes" open>
                  <summary>Other experience</summary>
                  {preview.unassigned_candidates.map((candidate, index) => (
                    <div key={candidate.source}>
                      <div className="fact-edit-row">
                        <label>
                          Experience
                          <textarea
                            value={candidate.text}
                            required
                            minLength={5}
                            maxLength={2000}
                            onChange={(event) =>
                              setPreview({
                                ...preview,
                                unassigned_candidates: preview.unassigned_candidates.map(
                                  (row, i) =>
                                    i === index ? { ...row, text: event.target.value } : row,
                                ),
                              })
                            }
                          />
                        </label>
                        <button
                          type="button"
                          aria-label={`Remove suggested experience ${index + 1}`}
                          onClick={() =>
                            setPreview({
                              ...preview,
                              unassigned_candidates: preview.unassigned_candidates.filter(
                                (_, i) => i !== index,
                              ),
                            })
                          }
                        >
                          ×
                        </button>
                      </div>
                      {candidate.source !== candidate.text && (
                        <ResumeQuotes quotes={[candidate.source]} />
                      )}
                    </div>
                  ))}
                </details>
              )}
            </fieldset>
          </form>
        ) : (
          <>
            <p id="resume-upload-help">
              Autofill profile sends the résumé text, including any contact details, to Rolewatch’s
              AI service to draft your profile. You can also fill in your profile below.
            </p>
            <label
              className="resume-dropzone"
              data-dragging={draggingResume && !resumeDisabled}
              onDragOver={(event) => {
                event.preventDefault();
                event.dataTransfer.dropEffect = resumeDisabled ? 'none' : 'copy';
                if (!resumeDisabled) setDraggingResume(true);
              }}
              onDragLeave={() => setDraggingResume(false)}
              onDrop={(event) => {
                event.preventDefault();
                setDraggingResume(false);
                chooseResume(event.dataTransfer.files);
              }}
            >
              <input
                className="sr-only"
                type="file"
                aria-label={chooseResumeLabel}
                accept={resumeAccept}
                disabled={resumeDisabled}
                aria-describedby={`resume-file-types ${resumeUploadDescription}`}
                onChange={(event) => {
                  if (event.currentTarget.files) chooseResume(event.currentTarget.files);
                  event.currentTarget.value = '';
                }}
              />
              <span className="resume-upload-mark" aria-hidden="true">
                ↑
              </span>
              <strong>
                {chooseResumeLabel} <span>or drop it here</span>
              </strong>
              <span id="resume-file-types">PDF with selectable text, DOCX, or TXT · 5 MB max</span>
            </label>
            {selectedResume && (
              <div className="resume-selection">
                <div className="resume-filename">
                  <strong>{selectedResume.file.name}</strong>
                  <span>Selected file</span>
                </div>
                <div className="resume-actions">
                  <button
                    type="button"
                    className="quiet"
                    disabled={resumeDisabled}
                    onClick={() => {
                      resetAction();
                      setInputError(null);
                      setSelectedResume(null);
                    }}
                  >
                    Clear file
                  </button>
                  <button
                    type="button"
                    disabled={resumeDisabled}
                    aria-describedby={resumeUploadDescription}
                    onClick={() =>
                      runAction({
                        section: 'resume-preview',
                        perform: () => previewFile(selectedResume),
                      })
                    }
                  >
                    Autofill profile
                  </button>
                </div>
              </div>
            )}
            {busy && action?.section === 'resume-preview' && (
              <p className="resume-progress" role="status">
                Reading résumé and preparing profile suggestions…
              </p>
            )}
            {resumeError && (
              <div id="resume-preview-error" className="error" role="alert">
                {resumeError}
              </div>
            )}
            {guidedSetup && !profile.facts.length && !selectedResume && (
              <a className="setup-manual" href="#profile-skills">
                Add a skill manually
              </a>
            )}
            {profile.resume && (
              <div className="resume-last-import">
                <span className="resume-filename">Last imported · {profile.resume.filename}</span>
                {!guidedSetup && (
                  <WorkspaceLink href="/app?view=criteria">Review search preferences</WorkspaceLink>
                )}
              </div>
            )}
            {dirty && <p>Save your profile edits before importing a résumé.</p>}
          </>
        )}
      </section>
      {!preview && (
        <>
          <section className="manual-facts">
            <h2 id="profile-skills" tabIndex={-1}>
              Skills you have
            </h2>
            {skills.length ? (
              <ul className="skill-chips" role="list">
                {skills.map((item) => (
                  <ProfileChip
                    key={item.id}
                    label={item.name}
                    removeLabel={`Remove ${item.name}`}
                    disabled={busy || dirty}
                    onRemove={() =>
                      save(
                        profile.facts.filter((fact) => fact.id !== item.id),
                        undefined,
                        undefined,
                        'skills',
                      )
                    }
                  />
                ))}
              </ul>
            ) : (
              <p>No skills added yet.</p>
            )}
            <form
              onSubmit={(event) => {
                event.preventDefault();
                const name = skill.trim();
                if (!name) return;
                if (skills.some((item) => item.name.toLowerCase() === name.toLowerCase())) {
                  setInputError({ section: 'skills', text: 'That skill is already saved.' });
                  return;
                }
                save(
                  [
                    ...profile.facts,
                    { id: `skill-manual-${crypto.randomUUID()}`, text: `Skill: ${name}` },
                  ],
                  undefined,
                  () => setSkill(''),
                  'skills',
                );
              }}
            >
              <label>
                Add a skill{' '}
                <input
                  aria-describedby={sectionError('skills') ? 'skills-error' : undefined}
                  value={skill}
                  maxLength={100}
                  onChange={(event) => {
                    setSkill(event.target.value);
                    setInputError(null);
                    if (!busy) resetAction();
                  }}
                  placeholder="e.g. Python"
                />
              </label>{' '}
              <button disabled={busy || dirty || !skill.trim()}>Add skill</button>
              {sectionError('skills') && (
                <div id="skills-error" className="error" role="alert">
                  {sectionError('skills')}
                </div>
              )}
              {message && action?.section === 'skills' && (
                <>
                  <p className="notice" role="status">
                    {message}
                  </p>
                  {continueSetup}
                </>
              )}
            </form>
          </section>
          <section className="manual-facts">
            <h2>Skills you don’t have</h2>
            <p>Rolewatch can screen out a job if it requires a skill you list here.</p>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                const name = missingSkill.trim();
                if (!name) return;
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
                save(profile.facts, [...missingSkills, name], () => setMissingSkill(''), 'missing');
              }}
            >
              <label>
                Add a missing skill{' '}
                <input
                  aria-describedby={sectionError('missing') ? 'missing-skill-error' : undefined}
                  value={missingSkill}
                  maxLength={100}
                  onChange={(event) => {
                    setMissingSkill(event.target.value);
                    setInputError(null);
                    if (!busy) resetAction();
                  }}
                />
              </label>
              <button disabled={busy || dirty || !missingSkill.trim()}>Add missing skill</button>
              {sectionError('missing') && (
                <div id="missing-skill-error" className="error" role="alert">
                  {sectionError('missing')}
                </div>
              )}
              {message && action?.section === 'missing' && (
                <p className="notice" role="status">
                  {message}
                </p>
              )}
            </form>
            {missingSkills.length > 0 && (
              <ul className="skill-chips" role="list">
                {missingSkills.map((item) => (
                  <ProfileChip
                    key={item}
                    label={item}
                    removeLabel={`Remove missing skill ${item}`}
                    disabled={busy || dirty}
                    onRemove={() =>
                      save(
                        profile.facts,
                        missingSkills.filter((skill) => skill !== item),
                        undefined,
                        'missing',
                      )
                    }
                  />
                ))}
              </ul>
            )}
          </section>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              save(profile.facts);
            }}
          >
            <fieldset className="form-controls" disabled={busy}>
              <WorkHistory
                roles={profile.work_history ?? []}
                onChange={(work_history) => editProfile({ work_history })}
              />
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
              <h3>Languages</h3>
              <div className="brief-chips">
                {profile.languages.map((value) => (
                  <span className="brief-chip" key={value}>
                    {value}
                    <button
                      type="button"
                      aria-label={`Remove language ${value}`}
                      onClick={() =>
                        editProfile({
                          languages: profile.languages.filter((item) => item !== value),
                        })
                      }
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <div className="brief-add">
                <input
                  aria-label="Add a language"
                  value={language}
                  maxLength={100}
                  onChange={(event) => setLanguage(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      addLanguage();
                    }
                  }}
                />
                <button type="button" className="quiet" onClick={addLanguage}>
                  Add language
                </button>
              </div>
              <details className="manual-facts">
                <summary>Other experience ({experience.length})</summary>
                <button
                  type="button"
                  className="quiet"
                  onClick={() =>
                    editProfile({
                      facts: [...profile.facts, { id: `manual-${crypto.randomUUID()}`, text: '' }],
                    })
                  }
                >
                  Add experience
                </button>
                <div>
                  {experience.map((fact, index) => (
                    <div className="fact-edit-row" key={fact.id}>
                      <label>
                        Experience
                        <input
                          value={fact.text}
                          required
                          minLength={5}
                          onChange={(event) =>
                            editProfile({
                              facts: profile.facts.map((row) =>
                                row.id === fact.id ? { ...row, text: event.target.value } : row,
                              ),
                            })
                          }
                        />
                      </label>
                      <button
                        className="icon"
                        type="button"
                        aria-label={`Remove experience ${index + 1}`}
                        onClick={() =>
                          editProfile({ facts: profile.facts.filter((row) => row.id !== fact.id) })
                        }
                      >
                        ×
                      </button>
                    </div>
                  ))}
                </div>
              </details>
              <button type="submit">
                {busy && action?.section === 'profile' ? 'Saving…' : 'Save profile'}
              </button>
              {sectionError('profile') && (
                <div className="error" role="alert">
                  {sectionError('profile')}
                </div>
              )}
              {message && action?.section === 'profile' && (
                <>
                  <p className="notice save-feedback" role="status">
                    <span className="feedback-check">
                      <WorkspaceIcon name="check" />
                    </span>
                    {message}
                  </p>
                  {continueSetup}
                </>
              )}
            </fieldset>
          </form>
        </>
      )}
    </section>
  );
}
