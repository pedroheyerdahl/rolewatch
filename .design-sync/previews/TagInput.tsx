import { useState } from 'react';
import { Chip, TagInput } from 'rolewatch-web';

function TagField({ label, help, initial, disabled = false }: { label: string; help: string; initial: string[]; disabled?: boolean }) {
  const [values, setValues] = useState(initial);
  return (
    <div className="preferences-tag-field" data-pending-action={disabled || undefined}>
      <h3>{label}</h3>
      <p>{help}</p>
      <div className="input-chips">
        {values.map((value) => (
          <Chip
            key={value}
            label={value}
            disabled={disabled}
            removeLabel={`Remove ${value} from ${label}`}
            onRemove={() => setValues(values.filter((item) => item !== value))}
          />
        ))}
      </div>
      <TagInput values={values} onChange={setValues} inputLabel={`Add ${label}`} disabled={disabled} />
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
        <div className="input-chips">
          {languages.map((value) => (
            <Chip key={value} label={value} removeLabel={`Remove language ${value}`} onRemove={() => setLanguages(languages.filter((item) => item !== value))} />
          ))}
        </div>
        <TagInput
          values={languages}
          onChange={setLanguages}
          inputLabel="Add a language"
          buttonLabel="Add language"
          buttonClassName="quiet"
          maxLength={100}
          normalize={(value) => value.toLowerCase()}
        />
      </div>
    </div>
  );
}
