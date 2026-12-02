'use client';

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, send } from './api-client';
import { WorkspaceLink } from './workspace-link';
import { ProfileCredentials, WorkHistory } from './profile-records';
import type { Fact, ParsedResume, Profile } from './types';

const editableFact = (fact: Fact) => !fact.id.startsWith('work-') && !fact.id.startsWith('credential-');

export function ProfileEditor({ guidedSetup = false, active }: { guidedSetup?: boolean; active: boolean }) {
  const queryClient = useQueryClient();
  const profileQuery = useQuery({
    queryKey: ['profile'],
    queryFn: ({ signal }) => api<Profile>('profile', { signal }),
    enabled: active,
    subscribed: active,
  });
  const [draft, setDraft] = useState<Profile | null>(null);
  const profile = draft ?? profileQuery.data;
  const dirty = draft !== null;
  const [language, setLanguage] = useState('');
  const [skill, setSkill] = useState('');
  const [missingSkill, setMissingSkill] = useState('');
  const [message, setMessage] = useState('');
  const [inputError, setInputError] = useState('');

  const saveProfile = useMutation({
    mutationFn: ({ facts, missingSkills }: { facts: Fact[]; missingSkills?: string[] }) => send<Profile>('profile', 'PUT', {
      facts: facts.filter(editableFact), languages: profile?.languages,
      missing_skills: missingSkills ?? profile?.missing_skills ?? [],
      work_history: profile?.work_history?.map(role => ({
        ...role, responsibilities: role.responsibilities.map(value => value.trim()).filter(Boolean),
      })), education: profile?.education, certifications: profile?.certifications,
    }),
    onSuccess: saved => applySaved(saved, 'Profile saved.'),
  });
  const resume = useMutation({
    mutationFn: importFile,
    onSuccess: saved => applySaved(saved, 'Résumé imported. Review your work history, skills, education, and other imported profile fields.'),
  });
  const busy = saveProfile.isPending || resume.isPending;
  const error = inputError || (saveProfile.error ?? resume.error ?? profileQuery.error)?.message;

  async function applySaved(saved: Profile, notice: string) {
    await queryClient.cancelQueries({ queryKey: ['profile'] });
    queryClient.setQueryData(['profile'], saved);
    setDraft(null);
    setMessage(notice);
    await queryClient.invalidateQueries({ queryKey: ['run-latest', 'onboarding'] });
  }

  function clearFeedback() {
    setInputError('');
    setMessage('');
    saveProfile.reset();
    resume.reset();
  }

  function save(facts: Fact[], missingSkills?: string[], onSuccess?: () => void) {
    clearFeedback();
    saveProfile.mutate({ facts, missingSkills }, { onSuccess });
  }
  async function importFile(file: File) {
    const extension = file.name.split('.').pop()?.toLowerCase();
    const mime: Record<string, string> = { pdf: 'application/pdf', docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', txt: 'text/plain' };
    if (!extension || !mime[extension]) throw new Error('Choose a PDF, DOCX, or TXT file.');
    const result = await api<ParsedResume>('profile/resume/preview', {
      method: 'POST', headers: { 'Content-Type': mime[extension], 'X-Resume-Name': encodeURIComponent(file.name) }, body: file,
    });
    const { filename, skills, languages: spokenLanguages, work_history, education, certifications, unassigned_candidates } = result;
    if (![skills, spokenLanguages, work_history, education, certifications, unassigned_candidates]
      .some(values => values?.length)) throw new Error('No profile information could be read from this file.');
    return send<Profile>('profile/resume', 'PUT', {
      filename, skills: skills?.length ? skills : undefined, languages: spokenLanguages,
      work_history, education, certifications,
      candidates: (unassigned_candidates ?? []).map(({ source, text }) => ({ source, text })),
    });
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
    <section className="resume-import"><h2>Import from your résumé</h2>
      <p>Choose a PDF, DOCX, or TXT file to fill your work history, skills, and education.</p>
      {profile.resume && <>
        <p className="resume-filename">Last imported · {profile.resume.filename}</p>
        <p><WorkspaceLink href={guidedSetup ? '/?view=criteria&onboarding=1' : '/?view=criteria'}>Review search preferences</WorkspaceLink></p>
      </>}
      {dirty && <p>Save your profile edits before importing a résumé.</p>}
      <label className="button-link resume-file-button">Choose résumé<input className="sr-only" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain" disabled={busy || dirty} onChange={(event) => {
        const file = event.currentTarget.files?.[0]; if (file) { clearFeedback(); resume.mutate(file); } event.currentTarget.value = '';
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
  </section>;
}
