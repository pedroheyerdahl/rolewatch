import { useState } from 'react';
import { TagList } from 'rolewatch-web';

function TagField({ label, help, initial, disabled = false }: { label: string; help: string; initial: string[]; disabled?: boolean }) {
  const [values, setValues] = useState(initial);
  return (
    <div className="preferences-tag-field" data-pending-action={disabled || undefined}>
      <h3>{label}</h3>
      <p>{help}</p>
      <TagList
        values={values}
        onChange={setValues}
        inputLabel={`Add ${label}`}
        removeLabel={(value) => `Remove ${value} from ${label}`}
        disabled={disabled}
      />
    </div>
  );
}

export function SearchTargets() {
  return (
    <div className="preferences-tag-grid">
      <TagField
        label="Target roles"
        help="Job titles Rolewatch searches for."
        initial={['Senior Product Designer', 'Design Lead', 'UX Manager']}
      />
      <TagField
        label="Preferred employers"
        help="Companies Rolewatch checks on every run."
        initial={['Nubank', 'Shopify', 'GitLab']}
      />
    </div>
  );
}

export function Empty() {
  return (
    <div className="preferences-tag-grid">
      <TagField label="Excluded keywords" help="Skip postings that mention these terms." initial={[]} />
    </div>
  );
}

export function Saving() {
  return (
    <div className="preferences-tag-grid">
      <TagField label="Target roles" help="Job titles Rolewatch searches for." initial={['Staff Frontend Engineer', 'Tech Lead']} disabled />
    </div>
  );
}

export function Languages() {
  const [languages, setLanguages] = useState(['english', 'portuguese']);
  return (
    <div className="preferences-tag-grid">
      <div className="preferences-tag-field">
        <TagList
          values={languages}
          onChange={setLanguages}
          inputLabel="Add a language"
          removeLabel={(value) => `Remove language ${value}`}
        />
      </div>
    </div>
  );
}
