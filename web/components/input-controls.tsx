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

export function TagInput({
  values,
  onChange,
  inputLabel,
  buttonLabel,
  disabled,
  maxLength,
  normalize = (value) => value,
  buttonClassName,
  clearOnDuplicate = true,
}: {
  values: string[];
  onChange: (values: string[]) => void;
  inputLabel: string;
  buttonLabel?: string;
  disabled?: boolean;
  maxLength?: number;
  normalize?: (value: string) => string;
  buttonClassName?: string;
  clearOnDuplicate?: boolean;
}) {
  const t = useT(settingsMessages);
  const [draft, setDraft] = useState('');
  const add = () => {
    const value = normalize(draft.trim());
    if (!value || values.some((item) => item.toLowerCase() === value.toLowerCase())) {
      if (clearOnDuplicate) setDraft('');
      return;
    }
    onChange([...values, value]);
    setDraft('');
  };
  return (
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
      <button type="button" className={buttonClassName} disabled={disabled} onClick={add}>
        {buttonLabel ?? t('Add')}
      </button>
    </div>
  );
}
