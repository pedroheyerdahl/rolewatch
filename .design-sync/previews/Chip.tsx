import { useState } from 'react';
import { Chip, TagInput } from 'rolewatch-web';

export function Languages() {
  const [languages, setLanguages] = useState(['english', 'portuguese', 'spanish']);
  return (
    <div className="input-chips">
      {languages.map((value) => (
        <Chip
          key={value}
          label={value}
          removeLabel={`Remove language ${value}`}
          onRemove={() => setLanguages(languages.filter((item) => item !== value))}
        />
      ))}
    </div>
  );
}

export function Disabled() {
  return (
    <div className="input-chips">
      <Chip label="Product design" removeLabel="Remove Product design" onRemove={() => {}} disabled />
      <Chip label="UX research" removeLabel="Remove UX research" onRemove={() => {}} busy />
    </div>
  );
}

export function WithTagInput() {
  const [skills, setSkills] = useState(['TypeScript', 'React', 'PostgreSQL']);
  return (
    <div className="preferences-tag-grid">
      <div className="preferences-tag-field">
      <div className="input-chips">
        {skills.map((value) => (
          <Chip
            key={value}
            label={value}
            removeLabel={`Remove skill ${value}`}
            onRemove={() => setSkills(skills.filter((item) => item !== value))}
          />
        ))}
      </div>
      <TagInput values={skills} onChange={setSkills} inputLabel="Add a skill" buttonLabel="Add skill" buttonClassName="quiet" />
      </div>
    </div>
  );
}
