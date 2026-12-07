import { WorkspaceSidebar } from 'rolewatch-web';

const account = { name: 'Marina Costa', email: 'marina.costa@example.com', photoUrl: null };
const totals = { review: 18, applications: 7, skipped: 42, screened_out: 126 };

function Frame({ children }: { children: React.ReactNode }) {
  return (
    // The app sidebar fills the viewport; size it to its content at desktop width.
    <div className="app-shell preview-sidebar-frame" style={{ '--sidebar-width': '224px', gridTemplateColumns: 'var(--sidebar-width)', minHeight: 0 } as React.CSSProperties}>
      <style>{'.preview-sidebar-frame .app-sidebar { height: auto; }'}</style>
      {children}
    </div>
  );
}

export function Inbox() {
  return (
    <Frame>
      <WorkspaceSidebar pathname="/inbox" settingsActive={false} totals={totals} account={account} canAdmin={false} />
    </Frame>
  );
}

export function SettingsWithAdmin() {
  return (
    <Frame>
      <WorkspaceSidebar pathname="/settings" settingsActive totals={totals} account={account} canAdmin />
    </Frame>
  );
}
