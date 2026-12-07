import type { ParsedResume } from '../../../lib/types';

export function ProfilePreview({ profile }: { profile: ParsedResume }) {
  const { work_history: roles, skills, languages, education, certifications } = profile;
  const details = [
    { label: 'Languages', values: languages },
    { label: 'Education', values: education.map((item) => item.name) },
    { label: 'Certifications', values: certifications.map((item) => item.name) },
  ].filter(({ values }) => values.length > 0);

  return (
    <section className="onboarding-opening onboarding-profile" aria-label="Your experience">
      {roles.length > 0 && (
        <ul className="onboarding-profile-roles" aria-label="Work history">
          {roles.slice(0, 3).map((role) => (
            <li key={role.id}>
              <strong>{role.title}</strong>
              {role.company && <span>{role.company}</span>}
            </li>
          ))}
        </ul>
      )}
      {skills.length > 0 && (
        <ul className="onboarding-profile-skills" aria-label="Skills">
          {skills.slice(0, 8).map((skill) => (
            <li key={skill}>{skill}</li>
          ))}
        </ul>
      )}
      {details.length > 0 && (
        <dl>
          {details.map(({ label, values }) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{values.slice(0, 3).join(' · ')}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
