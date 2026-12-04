import { useCallback, useRef, useState, type ReactNode } from 'react';
import { api, send } from './api-client';
import { Chip } from './input-controls';
import {
  ProfileCredentials,
  ResumeQuotes,
  WorkHistory,
  workHistoryForSave,
} from './profile-records';
import type { ParsedResume, Profile } from './types';
import { SavedNotice } from './workflow-feedback';
import { WorkspaceLink, workspaceHref } from './workspace-link';

export type ResumeAction = 'resume-preview' | 'resume-save';

const resumeTypes = new Map([
  ['pdf', 'application/pdf'],
  ['docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  ['txt', 'text/plain'],
]);
const resumeAccept = Array.from(resumeTypes, ([extension, mime]) => `.${extension},${mime}`).join(
  ',',
);
const resumeSteps = ['Choose a file', 'Autofill profile', 'Review and save'];

export function ResumeImport({
  profile,
  preview,
  onPreviewChange,
  busy,
  dirty,
  guidedSetup,
  action,
  error,
  imported,
  continueSetup,
  resetAction,
  runAction,
  onImported,
}: {
  profile: Profile;
  preview: ResumeReview | null;
  onPreviewChange: (value: ResumeReview | null) => void;
  busy: boolean;
  dirty: boolean;
  guidedSetup: boolean;
  action?: ResumeAction;
  error?: string;
  imported: boolean;
  continueSetup: ReactNode;
  resetAction: () => void;
  runAction: (action: { section: ResumeAction; perform: () => Promise<void> }) => void;
  onImported: (saved: Profile) => Promise<void>;
}) {
  const [selectedResume, setSelectedResume] = useState<{ file: File; contentType: string } | null>(
    null,
  );
  const [draggingResume, setDraggingResume] = useState(false);
  const [fileError, setFileError] = useState<string>();
  const resumeHeading = useRef<HTMLHeadingElement>(null);
  const resumeDisabled = busy || dirty;
  const resumeStep = preview ? 2 : selectedResume ? 1 : 0;
  const chooseResumeLabel = selectedResume ? 'Choose another résumé' : 'Choose résumé';
  const resumeError = fileError ?? error;
  const resumeUploadDescription = resumeError
    ? 'resume-upload-help resume-preview-error'
    : 'resume-upload-help';
  const showGuidedNext = !selectedResume && continueSetup;
  function chooseResume(files: FileList) {
    const file = files[0];
    if (resumeDisabled || !file) return;
    resetAction();
    setFileError(undefined);
    const dot = file.name.lastIndexOf('.');
    const contentType =
      dot >= 0 ? resumeTypes.get(file.name.slice(dot + 1).toLowerCase()) : undefined;
    if (files.length > 1 || !contentType) {
      setFileError('Choose one PDF, DOCX, or TXT file.');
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
    onPreviewChange({ ...result, suggestedSkills: result.skills });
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
    await onImported(saved);
    setSelectedResume(null);
    onPreviewChange(null);
    resumeHeading.current?.focus();
  }
  return (
    <section className="resume-import" aria-labelledby="resume-heading">
      <h2 id="resume-heading" ref={resumeHeading} tabIndex={-1}>
        Résumé
      </h2>
      {!preview && imported && <SavedNotice>Résumé imported.</SavedNotice>}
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
        <ResumeReviewForm
          preview={preview}
          onChange={onPreviewChange}
          busy={busy}
          saving={busy && action === 'resume-save'}
          resumeError={resumeError}
          hasResume={!!profile.resume}
          onSave={() => runAction({ section: 'resume-save', perform: () => saveImport(preview) })}
          onCancel={() => {
            resetAction();
            onPreviewChange(null);
            resumeHeading.current?.focus();
          }}
        />
      ) : (
        <>
          <p id="resume-upload-help">
            Autofill profile sends the résumé text, including any contact details, to Rolewatch’s AI
            service to draft your profile. You can also fill in your profile below.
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
                    setFileError(undefined);
                    setSelectedResume(null);
                  }}
                >
                  Clear file
                </button>
                <button
                  type="button"
                  disabled={resumeDisabled}
                  aria-describedby={resumeUploadDescription}
                  onClick={() => {
                    setFileError(undefined);
                    runAction({
                      section: 'resume-preview',
                      perform: () => previewFile(selectedResume),
                    });
                  }}
                >
                  Autofill profile
                </button>
              </div>
            </div>
          )}
          {busy && action === 'resume-preview' && (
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
            <a className="guided-setup-manual" href="#profile-skills">
              Add a skill manually
            </a>
          )}
          {profile.resume && (
            <div className="resume-last-import">
              <span className="resume-filename">Last imported · {profile.resume.filename}</span>
              {!guidedSetup && (
                <WorkspaceLink href={workspaceHref('search-preferences')}>
                  Review search preferences
                </WorkspaceLink>
              )}
            </div>
          )}
          {dirty && <p>Save your profile edits before importing a résumé.</p>}
        </>
      )}
    </section>
  );
}

export type ResumeReview = ParsedResume & { suggestedSkills: string[] };

function ResumeReviewForm({
  preview,
  onChange,
  onSave,
  onCancel,
  busy,
  saving,
  resumeError,
  hasResume,
}: {
  preview: ResumeReview;
  onChange: (preview: ResumeReview) => void;
  onSave: () => void;
  onCancel: () => void;
  busy: boolean;
  saving: boolean;
  resumeError?: string;
  hasResume: boolean;
}) {
  const focusReview = useCallback((heading: HTMLHeadingElement | null) => heading?.focus(), []);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSave();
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
            <strong>Original résumé wording</strong> where available to compare it with the draft.
          </p>
          {hasResume && <p>Saving can update previously imported details.</p>}
        </div>
        <div className="resume-actions">
          <button type="button" className="quiet" disabled={busy} onClick={onCancel}>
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
      {saving && (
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
                    <Chip
                      listItem
                      key={item}
                      label={item}
                      removeLabel={`Remove suggested ${term} ${item}`}
                      onRemove={() =>
                        onChange({ ...preview, [field]: items.filter((value) => value !== item) })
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
          onChange={(work_history) => onChange({ ...preview, work_history })}
        />
        <ProfileCredentials
          type="education"
          records={preview.education}
          onChange={(education) => onChange({ ...preview, education })}
        />
        <ProfileCredentials
          type="certifications"
          records={preview.certifications}
          onChange={(certifications) => onChange({ ...preview, certifications })}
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
                        onChange({
                          ...preview,
                          unassigned_candidates: preview.unassigned_candidates.map((row, i) =>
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
                      onChange({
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
  );
}
