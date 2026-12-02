'use client';

import { useEffect, useState } from 'react';
import { api, send } from './api-client';
import type { Fact, Profile, ResumeCandidate, ResumePreview } from './types';

export function ProfileEditor() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [languages, setLanguages] = useState('');
  const [skill, setSkill] = useState('');
  const [preview, setPreview] = useState<ResumePreview | null>(null);
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [dirty, setDirty] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);

  useEffect(() => {
    api<Profile>('profile').then((data) => { setProfile(data); setLanguages(data.languages.join(', ')); })
      .catch((reason) => setError(reason instanceof Error ? reason.message : 'Could not load profile.'));
  }, []);

  async function action(fn: () => Promise<void>) {
    setBusy(true); setError(''); setMessage('');
    try { await fn(); } catch (reason) { setError(reason instanceof Error ? reason.message : 'Something went wrong.'); }
    finally { setBusy(false); }
  }
  async function save(facts: Fact[], nextLanguages = languages) {
    const saved = await send<Profile>('profile', 'PUT', { facts, languages: nextLanguages.split(',').map((x) => x.trim()).filter(Boolean) });
    setProfile(saved); setLanguages(saved.languages.join(', ')); setDirty(false);
    setMessage('Profile saved.');
  }
  async function readFile(file: File) {
    const extension = file.name.split('.').pop()?.toLowerCase();
    const mime: Record<string, string> = { pdf: 'application/pdf', docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', txt: 'text/plain' };
    if (!extension || !mime[extension]) throw new Error('Choose a PDF, DOCX, or TXT file.');
    const result = await api<Omit<ResumePreview, 'candidates'> & { candidates: Omit<ResumeCandidate, 'selected'>[] }>('profile/resume/preview', {
      method: 'POST', headers: { 'Content-Type': mime[extension], 'X-Resume-Name': encodeURIComponent(file.name) }, body: file,
    });
    setPreview({ ...result, candidates: result.candidates.map((candidate) => ({ ...candidate, selected: true })) });
    setSelectedSkills(result.skills);
  }
  if (!profile) return <section className="page-section"><p>{error || 'Loading profile…'}</p></section>;
  const skills = profile.facts.filter((fact) => fact.id.startsWith('skill-'));
  const experience = profile.facts.filter((fact) => !fact.id.startsWith('skill-'));
  const removals = preview ? [...preview.retired.filter((item) => !item.preserved).map((item) => item.text),
    ...preview.candidates.filter((item) => !item.selected && item.retire_on_deselect).map((item) => item.retire_on_deselect as string)] : [];
  return <section className="page-section profile-page">
    <p className="section-intro">Your résumé and skills provide evidence for matching against your search brief.</p>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    {preview ? <section className="resume-preview">
      <h2>Review résumé</h2><p>{preview.filename}</p>
      <p>Select the skills you want to use as evidence.</p>
      {preview.skills.length ? <div className="resume-additions">{preview.skills.map((item) => <label key={item} style={{ display: 'inline-block', margin: '0 14px 10px 0' }}>
        <input type="checkbox" checked={selectedSkills.includes(item)} disabled={busy} onChange={(event) => setSelectedSkills(event.target.checked ? [...selectedSkills, item] : selectedSkills.filter((name) => name !== item))} /> {item}
      </label>)}</div> : <p>No recognized skills found. You can add skills manually.</p>}
      {preview.candidates.length > 0 && <details className="resume-changes"><summary>Review experience ({preview.candidates.length})</summary>
        <ul className="resume-additions">{preview.candidates.map((candidate) => <li key={candidate.id}><label>
          <input type="checkbox" checked={candidate.selected} disabled={busy} onChange={(event) => setPreview({ ...preview, candidates: preview.candidates.map((row) => row.id === candidate.id ? { ...row, selected: event.target.checked } : row) })} /> {candidate.text}
        </label> <button type="button" className="quiet" disabled={busy} onClick={() => setEditing(editing === candidate.id ? null : candidate.id)}>{editing === candidate.id ? 'Done' : 'Edit'}</button>
        {editing === candidate.id && <label className="resume-statement-edit">Edit statement<textarea value={candidate.text} maxLength={2000} onChange={(event) => setPreview({ ...preview, candidates: preview.candidates.map((row) => row.id === candidate.id ? { ...row, text: event.target.value } : row) })} /></label>}
        </li>)}</ul></details>}
      {removals.length > 0 && <details className="resume-changes" open><summary>Experience removed from matching ({removals.length})</summary><ul>{removals.map((text, index) => <li key={index}>{text}</li>)}</ul><p>Edited and manual experience is preserved.</p></details>}
      <p>Replacing this résumé also refreshes its imported skills. Manually added skills are preserved.</p>
      <div className="resume-actions"><button disabled={busy || preview.candidates.some((row) => row.selected && row.text.trim().length < 5)} onClick={() => void action(async () => {
        const saved = await send<Profile>('profile/resume', 'PUT', { filename: preview.filename, skills: selectedSkills,
          candidates: preview.candidates.filter((row) => row.selected).map(({ source, text }) => ({ source, text })) });
        setProfile(saved); setPreview(null); setMessage('Résumé saved.');
      })}>Save to profile</button><button className="quiet" disabled={busy} onClick={() => setPreview(null)}>Cancel</button></div>
    </section> : <>
      <section className="resume-import"><h2>Import from your résumé</h2>
        <p>Choose a PDF, DOCX, or TXT file and review suggested skills and experience before saving. When model assessment is enabled, your résumé text is sent to the configured model provider.</p>
        {profile.resume && <p className="resume-filename">Last imported · {profile.resume.filename}</p>}
        {dirty && <p>Save your profile edits before importing a résumé.</p>}
        <label className="button-link resume-file-button">Choose file<input className="sr-only" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain" disabled={busy || dirty} onChange={(event) => {
          const file = event.currentTarget.files?.[0]; if (file) void action(() => readFile(file)); event.currentTarget.value = '';
        }} /></label> {busy && <span role="status">Working…</span>}
      </section>
      <section className="manual-facts"><h2>Your skills ({skills.length})</h2><p>Skills are supporting evidence for matching.</p>
        <form onSubmit={(event) => { event.preventDefault(); const name = skill.trim(); if (!name) return;
          if (skills.some((item) => item.text.slice(7).toLowerCase() === name.toLowerCase())) { setError('That skill is already saved.'); return; }
          void action(async () => { await save([...profile.facts, { id: `skill-manual-${crypto.randomUUID()}`, text: `Skill: ${name}` }]); setSkill(''); }); }}>
          <label>Add a skill <input value={skill} maxLength={100} onChange={(event) => setSkill(event.target.value)} placeholder="e.g. Python" /></label> <button disabled={busy || dirty || !skill.trim()}>Add skill</button>
        </form>
        {skills.length ? <ul>{skills.map((item) => <li key={item.id}>{item.text.slice(7)} <small>{item.id.startsWith('skill-resume-') ? 'Résumé' : 'Manual'}</small> <button type="button" className="quiet" disabled={busy || dirty} aria-label={`Remove ${item.text.slice(7)}`} onClick={() => void action(() => save(profile.facts.filter((fact) => fact.id !== item.id)))}>Remove</button></li>)}</ul> : <p>No skills added yet.</p>}
      </section>
      <form onSubmit={(event) => { event.preventDefault(); void action(() => save(profile.facts)); }}>
        <div className="profile-fields"><label>Languages<input value={languages} onChange={(event) => { setLanguages(event.target.value); setDirty(true); }} /></label></div>
        <details className="manual-facts"><summary>Manage saved experience ({experience.length})</summary>
          <button type="button" className="quiet" onClick={() => { setProfile({ ...profile, facts: [...profile.facts, { id: `manual-${crypto.randomUUID()}`, text: '' }] }); setDirty(true); }}>Add experience</button>
          <div className="fact-editor">{experience.map((fact, index) => <div className="fact-edit-row" key={fact.id}>
            <label>Fact text<input value={fact.text} required minLength={5} onChange={(event) => { setProfile({ ...profile, facts: profile.facts.map((row) => row.id === fact.id ? { ...row, text: event.target.value } : row) }); setDirty(true); }} /></label>
            <button className="icon" type="button" aria-label={`Remove fact ${index + 1}`} onClick={() => { setProfile({ ...profile, facts: profile.facts.filter((row) => row.id !== fact.id) }); setDirty(true); }}>×</button>
          </div>)}</div></details><button disabled={busy} type="submit">Save profile</button>
      </form>
    </>}
  </section>;
}
