'use client';

import { Select } from '@base-ui/react/select';
import { useCallback, useMemo, useRef } from 'react';
import { WorkspaceIcon } from './workspace-icon';

export function WorkspaceSelect<Value extends string>({
  label,
  hideLabel,
  className,
  value,
  options,
  onChange,
  disabled,
  name,
  required,
  autoFocus,
}: {
  label: string;
  hideLabel?: boolean;
  className?: string;
  value: Value;
  options: readonly { value: Value; label: string }[];
  onChange: (value: Value) => void;
  disabled?: boolean;
  name?: string;
  required?: boolean;
  autoFocus?: boolean;
}) {
  const portalContainer = useRef<HTMLElement | null>(null);
  const setTrigger = useCallback((trigger: HTMLButtonElement | null) => {
    // Keep focus and dismissal within the owning disclosure or dialog when present.
    portalContainer.current = trigger?.closest<HTMLElement>('details, dialog') ?? null;
  }, []);
  const items = useMemo(
    () =>
      options.map((option) => (
        <Select.Item key={option.value} value={option.value} className="select-option">
          {option.value === value && <WorkspaceIcon name="check" />}
          <Select.ItemText>{option.label}</Select.ItemText>
        </Select.Item>
      )),
    [options, value],
  );
  return (
    <Select.Root
      items={options}
      value={value}
      disabled={disabled}
      name={name}
      required={required}
      modal={false}
      highlightItemOnHover={false}
      onValueChange={(next) => {
        if (next !== null && next !== value) onChange(next);
      }}
    >
      <label className={className}>
        {hideLabel ? <span className="sr-only">{label}</span> : label}
        <Select.Trigger ref={setTrigger} className="select-trigger" autoFocus={autoFocus}>
          <Select.Value className="select-value" />
          <WorkspaceIcon name="chevronDown" />
        </Select.Trigger>
      </label>
      <Select.Portal container={portalContainer}>
        <Select.Positioner
          className="select-positioner"
          alignItemWithTrigger={false}
          positionMethod="fixed"
          sideOffset={5}
        >
          <Select.Popup className="select-menu" aria-label={label}>
            {items}
          </Select.Popup>
        </Select.Positioner>
      </Select.Portal>
    </Select.Root>
  );
}
