import type { ComponentProps } from 'react';

type PopupProps = Pick<ComponentProps<'details'>, 'children' | 'className' | 'name' | 'onToggle'>;

export function Popup({ className, ...props }: PopupProps) {
  return <details {...props} className={`popup ${className ?? ''}`}
    onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
    }}
    onKeyDown={(event) => {
      if (event.key !== 'Escape' || !event.currentTarget.open) return;
      event.preventDefault();
      event.stopPropagation();
      event.currentTarget.open = false;
      event.currentTarget.querySelector('summary')?.focus();
    }} />;
}
