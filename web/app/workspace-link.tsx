import Link from 'next/link';
import type { ComponentProps } from 'react';

export function WorkspaceLink({
  href,
  onNavigate,
  ...props
}: ComponentProps<'a'> & { href: string; onNavigate?: () => void }) {
  return (
    <Link
      {...props}
      href={href}
      prefetch={false}
      onNavigate={(event) => {
        event.preventDefault();
        onNavigate?.();
        window.history.pushState(null, '', href);
      }}
    />
  );
}
