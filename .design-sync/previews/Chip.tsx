import { useState } from 'react';
import { Chip, TagList } from 'rolewatch-web';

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

export function WithTagList() {
  const [skills, setSkills] = useState(['TypeScript', 'React', 'PostgreSQL']);
  return (
    <div className="preferences-tag-grid">
      <div className="preferences-tag-field">
        <TagList
          values={skills}
          onChange={setSkills}
          inputLabel="Add a skill"
          removeLabel={(value) => `Remove skill ${value}`}
        />
      </div>
    </div>
  );
}
