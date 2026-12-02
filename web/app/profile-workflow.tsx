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
  const [inputError, setInputError] = useState('');

  const { mutate: runAction, isPending: busy, error: actionError } = useMutation({
    mutationFn: (action: () => Promise<void>) => action(),
    onMutate: () => { setInputError(''); setMessage(''); },
  });
  const error = inputError || (actionError ?? profileQuery.error)?.message;

  async function applySaved(saved: Profile, notice: string) {
    await queryClient.cancelQueries({ queryKey: ['profile'] });
    queryClient.setQueryData(['profile'], saved);
    setDraft(null);
    setMessage(notice);
    await queryClient.invalidateQueries({ queryKey: ['run-latest', 'onboarding'] });
  }

  function save(facts: Fact[], missingSkills?: string[], onSuccess?: () => void) {
    runAction(async () => {
      const saved = await send<Profile>('profile', 'PUT', {
        facts: facts.filter(editableFact), languages: profile?.languages,
        missing_skills: missingSkills ?? profile?.missing_skills ?? [],
        work_history: profile?.work_history?.map(role => ({
          ...role, responsibilities: role.responsibilities.map(value => value.trim()).filter(Boolean),
        })), education: profile?.education, certifications: profile?.certifications,
      });
      await applySaved(saved, 'Profile saved.');
      onSuccess?.();
    });
  }
  async function previewFile(file: File) {
    const extension = file.name.split('.').pop()?.toLowerCase();
    const mime: Record<string, string> = { pdf: 'application/pdf', docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', txt: 'text/plain' };
    if (!extension || !mime[extension]) throw new Error('Choose a PDF, DOCX, or TXT file.');
    const result = await api<ParsedResume>('profile/resume/preview', {
      method: 'POST', headers: { 'Content-Type': mime[extension], 'X-Resume-Name': encodeURIComponent(file.name) }, body: file,
    });
    if (![result.skills, result.languages, result.work_history, result.education, result.certifications, result.unassigned_candidates]
      .some(values => values?.length)) throw new Error('No profile information could be read from this file.');
    setPreview(result);
  }
  async function saveImport(result: ParsedResume) {
    const { filename, skills, languages: spokenLanguages, work_history, work_source_quotes, education, certifications, unassigned_candidates } = result;
    const saved = await send<Profile>('profile/resume', 'PUT', {
      filename, skills: skills?.length ? skills : undefined, languages: spokenLanguages,
      work_history: work_history.map(role => ({
        ...role, responsibilities: role.responsibilities.map(value => value.trim()).filter(Boolean),
      })),
      work_sources: work_source_quotes && [...new Set(work_history.flatMap(role => work_source_quotes[role.id] ?? []))],
      education, certifications,
      candidates: (unassigned_candidates ?? []).map(({ source, text, suggested_text }) => ({ source, text, suggested_text })),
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
  if (!profile) return <section className="page-section"><p>{error || 'Loading profile…'}</p></section>;
  const skills = profile.facts.filter((fact) => fact.id.startsWith('skill-'));
  const missingSkills = profile.missing_skills ?? [];
  const experience = profile.facts.filter(fact => editableFact(fact) && !fact.id.startsWith('skill-'));
  function editProfile(change: Partial<Profile>) {
    setDraft(current => {
      const base = current ?? profile;
      return base ? { ...base, ...change } : null;
    });
  }
  return <section className="page-section profile-page">
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    {preview ? <form className="resume-preview" onSubmit={event => { event.preventDefault(); runAction(() => saveImport(preview)); }}>
      <fieldset className="form-controls" disabled={busy}>
        <h2>Review résumé</h2><p>{preview.filename}</p>
        <p>Edit the experience Rolewatch will use for job matching.</p>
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
        <button type="submit">Import résumé</button>{' '}
        <button type="button" className="quiet" onClick={() => setPreview(null)}>Cancel</button>
      </fieldset>
    </form> : <>
    <section className="resume-import"><h2>Import from your résumé</h2>
      <p>Choose a PDF, DOCX, or TXT file to review suggested work history, skills, and education. When configured, your résumé is sent to the model provider.</p>
      {profile.resume && <>
        <p className="resume-filename">Last imported · {profile.resume.filename}</p>
        <p><WorkspaceLink href={guidedSetup ? '/?view=criteria&onboarding=1' : '/?view=criteria'}>Review search preferences</WorkspaceLink></p>
      </>}
      {dirty && <p>Save your profile edits before importing a résumé.</p>}
      <label className="button-link resume-file-button">Choose résumé<input className="sr-only" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain" disabled={busy || dirty} onChange={(event) => {
        const file = event.currentTarget.files?.[0]; if (file) runAction(() => previewFile(file)); event.currentTarget.value = '';
      }} /></label> {busy && <span role="status">Working…</span>}
    </section>
    <section className="manual-facts"><h2>Skills you have</h2>
      <form onSubmit={(event) => { event.preventDefault(); const name = skill.trim(); if (!name) return;
        if (skills.some((item) => item.text.slice(7).toLowerCase() === name.toLowerCase())) { setInputError('That skill is already saved.'); return; }
        save([...profile.facts, { id: `skill-manual-${crypto.randomUUID()}`, text: `Skill: ${name}` }], undefined, () => setSkill('')); }}>
        <label>Add a skill <input value={skill} maxLength={100} onChange={(event) => setSkill(event.target.value)} placeholder="e.g. Python" /></label> <button disabled={busy || dirty || !skill.trim()}>Add skill</button>
      </form>
      {skills.length ? <ul className="skill-chips">{skills.map(item => <li key={item.id}>{item.text.slice(7)}
        <button type="button" disabled={busy || dirty} aria-label={`Remove ${item.text.slice(7)}`}
          onClick={() => save(profile.facts.filter(fact => fact.id !== item.id))}>×</button>
      </li>)}</ul> : <p>No skills added yet.</p>}
    </section>
    <section className="manual-facts"><h2>Skills you don’t have</h2>
      <p>List skills you want Rolewatch to flag when a job requires them.</p>
      <form onSubmit={event => {
        event.preventDefault();
        const name = missingSkill.trim();
        if (!name) return;
        if (skills.some(item => item.text.slice(7).toLowerCase() === name.toLowerCase())) {
          setInputError('This skill is already listed under Skills you have.');
          return;
        }
        if (missingSkills.some(item => item.toLowerCase() === name.toLowerCase())) return;
        save(profile.facts, [...missingSkills, name], () => setMissingSkill(''));
      }}>
        <label>Add a missing skill <input value={missingSkill} maxLength={100} onChange={event => setMissingSkill(event.target.value)} /></label>
        <button disabled={busy || dirty || !missingSkill.trim()}>Add missing skill</button>
      </form>
      {missingSkills.length > 0 && <ul className="skill-chips">{missingSkills.map(item => <li key={item}>{item}
        <button type="button" disabled={busy || dirty} aria-label={`Remove missing skill ${item}`}
          onClick={() => save(profile.facts, missingSkills.filter(skill => skill !== item))}>×</button>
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
          <label>Fact text<input value={fact.text} required minLength={5} onChange={(event) => editProfile({ facts: profile.facts.map((row) => row.id === fact.id ? { ...row, text: event.target.value } : row) })} /></label>
          <button className="icon" type="button" aria-label={`Remove fact ${index + 1}`} onClick={() => editProfile({ facts: profile.facts.filter((row) => row.id !== fact.id) })}>×</button>
        </div>)}</div></details><button type="submit">Save profile</button>
      </fieldset>
    </form>
    </>}
  </section>;
}
