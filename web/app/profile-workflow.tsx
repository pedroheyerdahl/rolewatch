'use client';
import type { Fact, Profile, ResumeCandidate, ResumePreview } from './types';
import type { FormEvent } from 'react';
import { useState } from 'react';

function ResumeReview({ preview, currentFilename, disabled, onCandidate, onSave, onCancel }: {
  preview: ResumePreview; currentFilename?: string; disabled: boolean;
  onCandidate: (id: string, patch: Partial<ResumeCandidate>) => void;
  onSave: () => Promise<void>; onCancel: () => void;
}) {
  const [editing, setEditing] = useState<string | null>(null);
  const additions = preview.candidates.filter((candidate) => !candidate.existing);
  const removals = preview.retired.filter((item) => !item.preserved);
  const selected = preview.candidates.filter((candidate) => candidate.selected);
  const selectedAdditions = additions.filter((candidate) => candidate.selected).length;
  const unchanged = !additions.length && !removals.length && currentFilename === preview.filename;
  const canSave = selected.length > 0 && selected.every((candidate) => candidate.text.trim().length >= 5);

  return <section className="resume-preview" aria-labelledby="resume-review-heading">
    <h2 id="resume-review-heading">Confirm résumé import</h2>
    <p className="resume-filename">{preview.filename}</p>
    <p className="resume-change-summary">
      {unchanged ? 'Your profile is already up to date.' : `${selectedAdditions} to add · ${preview.candidates.length - additions.length} already saved`}
    </p>
    {removals.length > 0 && <p className="field-help">Saving removes {removals.length} older résumé {removals.length === 1 ? 'statement' : 'statements'} from job matching.</p>}
    {additions.length > 0 && <details className="resume-changes">
      <summary>Review additions ({additions.length})</summary>
      <ul className="resume-additions">
        {additions.map((candidate, index) => <li key={candidate.id}>
          <div className="resume-addition">
            <label><input type="checkbox" checked={candidate.selected} disabled={disabled}
              onChange={(event) => onCandidate(candidate.id, { selected: event.target.checked })} />
              <span>{candidate.text || candidate.source}</span>
            </label>
            <button type="button" className="quiet" aria-expanded={editing === candidate.id}
              aria-label={`${editing === candidate.id ? 'Finish editing' : 'Edit'} addition ${index + 1}`}
              disabled={disabled} onClick={() => setEditing(editing === candidate.id ? null : candidate.id)}>
              {editing === candidate.id ? 'Done' : 'Edit'}
            </button>
          </div>
          {editing === candidate.id && <label className="resume-statement-edit">Edit statement
            <textarea rows={3} maxLength={2000} value={candidate.text} disabled={disabled}
              onChange={(event) => onCandidate(candidate.id, { text: event.target.value })} />
          </label>}
        </li>)}
      </ul>
    </details>}
    {removals.length > 0 && <details className="resume-changes">
      <summary>Review removals ({removals.length})</summary>
      <ul className="resume-removals">{removals.map((item, index) => <li key={index}>{item.text}</li>)}</ul>
    </details>}
    <div className="resume-actions">
      {!unchanged && <button type="button" disabled={disabled || !canSave} onClick={() => void onSave()}>{disabled ? 'Saving…' : 'Save to profile'}</button>}
      <button type="button" className="quiet" onClick={onCancel} disabled={disabled}>{unchanged ? 'Done' : 'Cancel'}</button>
    </div>
  </section>;
}

export function ProfileEditor({ profile, languagesDraft, busy, resumeBusy, resumeText, resumePreview, onSave, onFact, onAddFact, onRemoveFact, onResumeText, onResumeFile, onPreviewPaste, onResumeCandidate, onSaveResume, onCancelResume, onLanguages }: {
  profile: Profile | null; languagesDraft: string; busy: boolean; resumeBusy: boolean; resumeText: string; resumePreview: ResumePreview | null;
  onSave: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onFact: (index: number, field: keyof Fact, value: string) => void; onLanguages: (value: string) => void;
  onAddFact: () => void; onRemoveFact: (index: number) => void;
  onResumeText: (value: string) => void; onResumeFile: (file: File) => void; onPreviewPaste: () => void;
  onResumeCandidate: (id: string, patch: Partial<ResumeCandidate>) => void; onSaveResume: () => Promise<void>; onCancelResume: () => void;
}) {
  if (!profile) return <section className="page-section"><p>Loading profile…</p></section>;
  return <section className="page-section profile-page">
    <h1>Profile</h1>
    {resumePreview ? <ResumeReview preview={resumePreview} currentFilename={profile.resume?.filename} disabled={resumeBusy || busy}
      onCandidate={onResumeCandidate} onSave={onSaveResume} onCancel={onCancelResume} /> : <>
      <section className="resume-import" aria-labelledby="resume-heading">
        <h2 id="resume-heading">Résumé</h2>
        <p className="resume-filename">{profile.resume?.filename || 'Upload your résumé to add experience for job matching.'}</p>
        <div className="resume-actions">
          <label className="button-link resume-file-button">{profile.resume ? 'Replace PDF' : 'Upload PDF'}
            <input className="sr-only" type="file" accept="application/pdf,.pdf" disabled={resumeBusy || busy} onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              if (file) onResumeFile(file);
              event.currentTarget.value = '';
            }} />
          </label>
          {resumeBusy && <span role="status">Reading résumé…</span>}
        </div>
        <details className="resume-changes"><summary>Paste résumé text</summary>
          <label className="resume-statement-edit">Résumé text<textarea rows={5} value={resumeText} onChange={(event) => onResumeText(event.target.value)} /></label>
          <button type="button" className="quiet" disabled={resumeBusy || busy || !resumeText.trim()} onClick={onPreviewPaste}>Preview résumé</button>
        </details>
      </section>
      <form onSubmit={(event) => void onSave(event)}>
      <div className="profile-fields"><label>Languages<input value={languagesDraft} onChange={(event) => onLanguages(event.target.value)} /></label></div>
      <details className="manual-facts"><summary>Manage saved experience ({profile.facts.length})</summary>
        <div className="sectionhead profile-facts-head"><div><h2>Saved experience</h2></div><button className="quiet" type="button" onClick={onAddFact}>Add experience</button></div>
        <div className="fact-editor">{profile.facts.map((fact, index) => <div className="fact-edit-row" key={fact.id}>
          <label>Fact text<input value={fact.text} onChange={(event) => onFact(index, 'text', event.target.value)} required minLength={5} /></label>
          <button className="icon" type="button" aria-label={`Remove fact ${index + 1}`} onClick={() => onRemoveFact(index)}>×</button>
        </div>)}</div>
      </details>
      <button disabled={busy || resumeBusy} type="submit">Save profile</button>
      </form>
    </>}
  </section>;
}
