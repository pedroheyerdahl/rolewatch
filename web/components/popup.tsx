'use client';

import { useEffect, useRef, type ComponentProps } from 'react';

type PopupProps = Pick<
  ComponentProps<'details'>,
  'children' | 'className' | 'name' | 'onKeyDown' | 'onToggle'
>;

export function Popup({ className, onKeyDown, ...props }: PopupProps) {
  const popup = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    function dismissOutside(event: MouseEvent) {
      const details = popup.current;
      if (details?.open && !event.composedPath().includes(details)) details.open = false;
    }

    document.addEventListener('click', dismissOutside);
    return () => document.removeEventListener('click', dismissOutside);
  }, []);

  return (
    <details
      {...props}
      ref={popup}
      className={`popup ${className ?? ''}`}
      onClick={(event) => {
        const details = event.currentTarget;
        if (details.open && !details.contains(document.activeElement)) {
          details.querySelector('summary')?.focus({ preventScroll: true });
        }
      }}
      onKeyDown={(event) => {
        onKeyDown?.(event);
        const details = event.currentTarget;
        if (event.defaultPrevented || !details.open) return;
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          details.open = false;
          details.querySelector('summary')?.focus();
        } else if (event.key === 'Tab') {
          requestAnimationFrame(() => {
            if (!details.contains(document.activeElement)) details.open = false;
          });
        }
      }}
    />
  );
}
