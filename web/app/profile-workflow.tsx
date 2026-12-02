'use client';

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery, send } from './api-client';
import { WorkspaceLink } from './workspace-link';
import { ProfileCredentials, ResumeQuotes, WorkHistory } from './profile-records';
import type { Fact, ParsedResume, Profile } from './types';

const editableFact = (fact: Fact) => !fact.id.startsWith('work-') && !fact.id.startsWith('credential-');

export function ProfileEditor({ guidedSetup = false, active }: { guidedSetup?: boolean; active: boolean }) {
  const queryClient = useQueryClient();
  const profileQuery = useQuery({
    ...apiQuery<Profile>('profile'),
    enabled: active,
    subscribed: active,
  });
  const [preview, setPreview] = useState<ParsedResume | null>(null);
  const [draft, setDraft] = useState<Profile | null>(null);
  const profile = draft ?? profileQuery.data;
  const dirty = draft !== null;
  const [language, setLanguage] = useState('');
  const [skill, setSkill] = useState('');
  const [missingSkill, setMissingSkill] = useState('');
  const [message, setMessage] = useState('');
  const [inputError, setInputError] = useState<{ section: 'skills' | 'missing'; text: string } | null>(null);

  const { mutate: runAction, reset: resetAction, isPending: busy, error: actionError, variables: action } = useMutation({
    mutationFn: ({ perform }: { section: 'profile' | 'resume' | 'skills' | 'missing'; perform: () => Promise<void> }) => perform(),
    onMutate: () => { setInputError(null); setMessage(''); },
  });
  const isResumeAction = action?.section === 'resume';
  const resumeError = isResumeAction ? actionError?.message : undefined;
  const profileError = profileQuery.error?.message;
  const sectionError = (section: 'profile' | 'skills' | 'missing') =>
    (inputError?.section === section ? inputError.text : undefined) || (action?.section === section ? actionError?.message : undefined);

  async function applySaved(saved: Profile, notice: string) {
    await queryClient.cancelQueries({ queryKey: ['profile'] });
    queryClient.setQueryData(['profile'], saved);
    setDraft(null);
    setMessage(notice);
    await queryClient.invalidateQueries({ queryKey: ['run-latest', 'onboarding'] });
  }

  function save(facts: Fact[], missingSkills?: string[], onSuccess?: () => void, section: 'profile' | 'skills' | 'missing' = 'profile') {
    runAction({ section, perform: async () => {
      const saved = await send<Profile>('profile', 'PUT', {
        facts: facts.filter(editableFact), languages: profile?.languages,
        missing_skills: missingSkills ?? profile?.missing_skills ?? [],
        work_history: profile?.work_history?.map(role => ({
          ...role, responsibilities: role.responsibilities.map(value => value.trim()).filter(Boolean),
        })), education: profile?.education, certifications: profile?.certifications,
      });
      await applySaved(saved, 'Profile saved.');
      onSuccess?.();
    } });
  }
  async function previewFile(file: File) {
    const extension = file.name.split('.').pop()?.toLowerCase();
    const mime: Record<string, string> = { pdf: 'application/pdf', docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', txt: 'text/plain' };
    if (!extension || !mime[extension]) throw new Error('Choose a PDF, DOCX, or TXT file.');
    const result = await api<ParsedResume>('profile/resume/preview', {
      method: 'POST', headers: { 'Content-Type': mime[extension], 'X-Resume-Name': encodeURIComponent(file.name) }, body: file,
    });
    if (![result.skills, result.languages, result.work_history, result.education, result.certifications, result.unassigned_candidates]
      .some(values => values?.length)) throw new Error('No profile details were found. Try a different file or add your experience manually.');
    setPreview(result);
  }
  async function saveImport(result: ParsedResume) {
    const { filename, skills, languages: spokenLanguages, work_history, work_source_quotes, education, certifications, unassigned_candidates } = result;
    const saved = await send<Profile>('profile/resume', 'PUT', {
      filename, skills: skills?.length ? skills : undefined, languages: spokenLanguages,
      work_history: work_history.map(role => ({
        ...role, responsibilities: role.responsibilities.map(value => value.trim()).filter(Boolean),
      })),
      work_source_quotes,
      education, certifications,
      candidates: unassigned_candidates,
    });
    await applySaved(saved, 'Résumé imported.');
    setPreview(null);
  }
  function addLanguage() {
    const value = language.trim().toLowerCase();
    if (!value || !profile || profile.languages.includes(value)) return;
    editProfile({ languages: [...profile.languages, value] });
    setLanguage('');
  }
  if (!profile) return <section className="page-section">
    {profileError ? <div className="error" role="alert">{profileError}<button type="button" className="quiet" onClick={() => void profileQuery.refetch()}>Retry</button></div> : <p role="status">Loading profile…</p>}
  </section>;
  const skills = profile.facts.filter((fact) => fact.id.startsWith('skill-'));
  const missingSkills = profile.missing_skills ?? [];
  const experience = profile.facts.filter(fact => editableFact(fact) && !fact.id.startsWith('skill-'));
  function editProfile(change: Partial<Profile>) {
    resetAction();
    setMessage('');
    setDraft(current => {
      const base = current ?? profile;
      return base ? { ...base, ...change } : null;
    });
  }
  return <section className="page-section profile-page">
    {profileError && <div className="error" role="alert">{profileError}</div>}
    {preview ? <form className="resume-preview" onSubmit={event => {
      event.preventDefault();
      runAction({ section: 'resume', perform: () => saveImport(preview) });
    }}>
      <fieldset className="form-controls" disabled={busy}>
        <h2>Review profile draft</h2><p>{preview.filename}</p>
        <p>Check that the draft reflects your experience. Open <strong>Original résumé wording</strong> where available to compare it with the draft.</p>
        {([['skills', 'Skills', 'skill'], ['languages', 'Languages', 'language']] as const).map(([field, label, term]) =>
          <div key={field}><h3>{label}</h3>
            {preview[field].length ? <ul className="skill-chips">{preview[field].map(item => <li key={item}>{item}
              <button type="button" aria-label={`Remove suggested ${term} ${item}`}
                onClick={() => setPreview({ ...preview, [field]: preview[field].filter(value => value !== item) })}>×</button>
            </li>)}</ul> : <p>No {field} suggested.</p>}
          </div>)}
        <WorkHistory roles={preview.work_history} sourceQuotes={preview.work_source_quotes}
          onChange={work_history => setPreview({ ...preview, work_history })} />
        <ProfileCredentials type="education" records={preview.education} onChange={education => setPreview({ ...preview, education })} />
        <ProfileCredentials type="certifications" records={preview.certifications} onChange={certifications => setPreview({ ...preview, certifications })} />
        {preview.unassigned_candidates.length > 0 && <details className="resume-changes" open><summary>Other experience</summary>
          {preview.unassigned_candidates.map((candidate, index) => <div key={candidate.source}>
            <div className="fact-edit-row">
              <label>Experience<textarea value={candidate.text} required minLength={5} maxLength={2000}
                onChange={event => setPreview({ ...preview, unassigned_candidates: preview.unassigned_candidates.map((row, i) => i === index ? { ...row, text: event.target.value } : row) })} /></label>
              <button type="button" aria-label={`Remove suggested experience ${index + 1}`}
                onClick={() => setPreview({ ...preview, unassigned_candidates: preview.unassigned_candidates.filter((_, i) => i !== index) })}>×</button>
            </div>
            {candidate.source !== candidate.text && <ResumeQuotes quotes={[candidate.source]} />}
          </div>)}
        </details>}
        <button type="submit" aria-describedby={resumeError ? 'resume-save-error' : undefined}>Save to profile</button>{' '}
        <button type="button" className="quiet" onClick={() => { resetAction(); setPreview(null); }}>Cancel</button>
        {resumeError && <div id="resume-save-error" className="error" role="alert">{resumeError}</div>}
      </fieldset>
    </form> : <>
    <p className="field-help">For AI screening, Rolewatch sends your saved profile and job postings to its AI service to assess job fit.</p>
    <section className="resume-import"><h2>Import from your résumé</h2>
      <p id="resume-upload-help">Use a PDF with selectable text, a DOCX, or a TXT file. Choosing a file sends its text, including any contact details, to the AI service to draft your work history, skills, and other profile details. You can review the draft before saving or fill in your profile below.</p>
      {profile.resume && <>
        <p className="resume-filename">Last imported · {profile.resume.filename}</p>
        <p><WorkspaceLink href={guidedSetup ? '/?view=criteria&onboarding=1' : '/?view=criteria'}>Review search preferences</WorkspaceLink></p>
      </>}
      {dirty && <p>Save your profile edits before importing a résumé.</p>}
      <label className="button-link resume-file-button">Choose résumé<input className="sr-only" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain" disabled={busy || dirty}
        aria-describedby={resumeError ? 'resume-upload-help resume-preview-error' : 'resume-upload-help'} onChange={event => {
          const file = event.currentTarget.files?.[0];
          if (file) runAction({ section: 'resume', perform: () => previewFile(file) });
          event.currentTarget.value = '';
        }} /></label> {busy && isResumeAction && <span role="status">Preparing your profile draft…</span>}
      {resumeError && <div id="resume-preview-error" className="error" role="alert">{resumeError}</div>}
      {message && isResumeAction && <div className="notice" role="status">{message}</div>}
    </section>
    <section className="manual-facts"><h2>Skills you have</h2>
      <form onSubmit={(event) => { event.preventDefault(); const name = skill.trim(); if (!name) return;
        if (skills.some((item) => item.text.slice(7).toLowerCase() === name.toLowerCase())) { setInputError({ section: 'skills', text: 'That skill is already saved.' }); return; }
        save([...profile.facts, { id: `skill-manual-${crypto.randomUUID()}`, text: `Skill: ${name}` }], undefined, () => setSkill(''), 'skills'); }}>
        <label>Add a skill <input aria-describedby={sectionError('skills') ? 'skills-error' : undefined} value={skill} maxLength={100} onChange={(event) => { setSkill(event.target.value); setInputError(null); if (!busy) resetAction(); }} placeholder="e.g. Python" /></label> <button disabled={busy || dirty || !skill.trim()}>Add skill</button>
        {sectionError('skills') && <div id="skills-error" className="error" role="alert">{sectionError('skills')}</div>}
        {message && action?.section === 'skills' && <p className="notice" role="status">{message}</p>}
      </form>
      {skills.length ? <ul className="skill-chips">{skills.map(item => <li key={item.id}>{item.text.slice(7)}
        <button type="button" disabled={busy || dirty} aria-label={`Remove ${item.text.slice(7)}`}
          onClick={() => save(profile.facts.filter(fact => fact.id !== item.id), undefined, undefined, 'skills')}>×</button>
      </li>)}</ul> : <p>No skills added yet.</p>}
    </section>
    <section className="manual-facts"><h2>Skills you don’t have</h2>
      <p>Rolewatch can screen out a job if it requires a skill you list here.</p>
      <form onSubmit={event => {
        event.preventDefault();
        const name = missingSkill.trim();
        if (!name) return;
        if (skills.some(item => item.text.slice(7).toLowerCase() === name.toLowerCase())) {
          setInputError({ section: 'missing', text: 'This skill is already listed under Skills you have.' });
          return;
        }
        if (missingSkills.some(item => item.toLowerCase() === name.toLowerCase())) { setInputError({ section: 'missing', text: 'That missing skill is already saved.' }); return; }
        save(profile.facts, [...missingSkills, name], () => setMissingSkill(''), 'missing');
      }}>
        <label>Add a missing skill <input aria-describedby={sectionError('missing') ? 'missing-skill-error' : undefined} value={missingSkill} maxLength={100} onChange={event => { setMissingSkill(event.target.value); setInputError(null); if (!busy) resetAction(); }} /></label>
        <button disabled={busy || dirty || !missingSkill.trim()}>Add missing skill</button>
        {sectionError('missing') && <div id="missing-skill-error" className="error" role="alert">{sectionError('missing')}</div>}
        {message && action?.section === 'missing' && <p className="notice" role="status">{message}</p>}
      </form>
      {missingSkills.length > 0 && <ul className="skill-chips">{missingSkills.map(item => <li key={item}>{item}
        <button type="button" disabled={busy || dirty} aria-label={`Remove missing skill ${item}`}
          onClick={() => save(profile.facts, missingSkills.filter(skill => skill !== item), undefined, 'missing')}>×</button>
      </li>)}</ul>}
    </section>
    <form onSubmit={(event) => { event.preventDefault(); save(profile.facts); }}>
      <fieldset className="form-controls" disabled={busy}>
      <WorkHistory roles={profile.work_history ?? []} onChange={work_history => editProfile({ work_history })} />
      <ProfileCredentials type="education" records={profile.education ?? []}
        onChange={education => editProfile({ education })} />
      <ProfileCredentials type="certifications" records={profile.certifications ?? []}
        onChange={certifications => editProfile({ certifications })} />
      <h3>Languages</h3>
      <div className="brief-chips">{profile.languages.map(value => <span className="brief-chip" key={value}>{value}
        <button type="button" aria-label={`Remove language ${value}`}
          onClick={() => editProfile({ languages: profile.languages.filter(item => item !== value) })}>×</button>
      </span>)}</div>
      <div className="brief-add">
        <input aria-label="Add a language" value={language} maxLength={100} onChange={event => setLanguage(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); addLanguage(); } }} />
        <button type="button" className="quiet" onClick={addLanguage}>Add language</button>
      </div>
      <details className="manual-facts"><summary>Other experience ({experience.length})</summary>
        <button type="button" className="quiet" onClick={() => editProfile({ facts: [...profile.facts, { id: `manual-${crypto.randomUUID()}`, text: '' }] })}>Add experience</button>
        <div className="fact-editor">{experience.map((fact, index) => <div className="fact-edit-row" key={fact.id}>
          <label>Experience<input value={fact.text} required minLength={5} onChange={(event) => editProfile({ facts: profile.facts.map((row) => row.id === fact.id ? { ...row, text: event.target.value } : row) })} /></label>
          <button className="icon" type="button" aria-label={`Remove experience ${index + 1}`} onClick={() => editProfile({ facts: profile.facts.filter((row) => row.id !== fact.id) })}>×</button>
        </div>)}</div></details><button type="submit">Save profile</button>
      {sectionError('profile') && <div className="error" role="alert">{sectionError('profile')}</div>}
      {message && action?.section === 'profile' && <p className="notice" role="status">{message}</p>}
      </fieldset>
    </form>
    </>}
  </section>;
}
