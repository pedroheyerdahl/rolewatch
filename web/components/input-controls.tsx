import { useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { useState } from 'react';

export function toggleValue<T>(values: T[], value: T, checked: boolean): T[] {
  return checked ? [...values, value] : values.filter((item) => item !== value);
}

export function Chip({
  label,
  removeLabel,
  onRemove,
  disabled,
  busy,
  listItem = false,
}: {
  label: string;
  removeLabel: string;
  onRemove: () => void;
  disabled?: boolean;
  busy?: boolean;
  listItem?: boolean;
}) {
  const content = (
    <>
      {label}
      <button
        type="button"
        disabled={disabled}
        aria-busy={busy || undefined}
        aria-label={removeLabel}
        onClick={onRemove}
      >
        ×
      </button>
    </>
  );
  return listItem ? (
    <li className="input-chip">{content}</li>
  ) : (
    <span className="input-chip">{content}</span>
  );
}

/** Chips plus an input for a list of terms. The default length is the server's `Term` limit. */
export function TagList({
  values,
  onChange,
  inputLabel,
  removeLabel,
  disabled,
  maxLength = 100,
}: {
  values: string[];
  onChange: (values: string[]) => void;
  inputLabel: string;
  removeLabel: (value: string) => string;
  disabled?: boolean;
  maxLength?: number;
}) {
  const t = useT(settingsMessages);
  const [draft, setDraft] = useState('');
  const add = () => {
    const value = draft.trim();
    if (value && !values.some((item) => item.toLowerCase() === value.toLowerCase())) {
      onChange([...values, value]);
    }
    setDraft('');
  };
  return (
    <>
      <div className="input-chips">
        {values.map((value) => (
          <Chip
            key={value}
            label={value}
            disabled={disabled}
            removeLabel={removeLabel(value)}
            onRemove={() => onChange(values.filter((item) => item !== value))}
          />
        ))}
      </div>
      <div className="add-input">
        <input
          aria-label={inputLabel}
          disabled={disabled}
          value={draft}
          maxLength={maxLength}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              add();
            }
          }}
        />
        <button type="button" disabled={disabled} onClick={add}>
          {t('Add')}
        </button>
      </div>
    </>
  );
}
