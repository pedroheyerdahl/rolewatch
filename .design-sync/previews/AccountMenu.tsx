import { useEffect, useRef, type ReactNode } from 'react';
import { AccountMenu } from 'rolewatch-web';

const account = { name: 'Marina Costa', email: 'marina.costa@example.com', photoUrl: null };

// AccountMenu has no `open` prop; open its <details> after mount. The panel opens upward.
function Sidebar({ children, open = '' }: { children: ReactNode; open?: string }) {
  const cell = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open) cell.current?.querySelectorAll(open).forEach((el) => el.setAttribute('open', ''));
  }, [open]);
  return (
    <div ref={cell} style={{ width: 220, paddingTop: open ? 300 : 0 }}>
      {children}
    </div>
  );
}

export function Open() {
  return (
    <Sidebar open="details.account-menu">
      <AccountMenu account={account} signOutAction={async () => {}} />
    </Sidebar>
  );
}

export function ThemeExpanded() {
  return (
    <Sidebar open="details.account-menu, details.account-theme">
      <AccountMenu account={account} signOutAction={async () => {}} />
    </Sidebar>
  );
}

export function LocalWorkspace() {
  return (
    <Sidebar>
      <AccountMenu />
    </Sidebar>
  );
}

export function InDrawer() {
  return (
    <div style={{ width: 280 }}>
      <AccountMenu inDrawer account={account} signOutAction={async () => {}} />
    </div>
  );
}
