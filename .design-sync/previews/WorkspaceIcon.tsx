import { WorkspaceIcon } from 'rolewatch-web';

const names = [
  'shield', 'person', 'theme', 'logout', 'chevronDown', 'globe', 'menu', 'close',
  'collapseSidebar', 'expandSidebar', 'search', 'filters', 'info', 'back', 'check', 'clock',
  'circleCheck', 'circlePause', 'circleAlert', 'circleMinus', 'externalLink', 'inbox',
  'applications', 'skipped', 'screenedOut', 'history', 'stats', 'settings',
] as const;

export function AllIcons() {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 140px)', gap: 12 }}>
      {names.map((name) => (
        <div key={name} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--muted)' }}>
          <span style={{ display: 'grid', color: 'var(--ink)' }}>
            <WorkspaceIcon name={name} />
          </span>
          {name}
        </div>
      ))}
    </div>
  );
}

export function InheritsColor() {
  return (
    <div style={{ display: 'grid', gap: 8, fontSize: 14 }}>
      <span style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--ink)' }}>
        <WorkspaceIcon name="inbox" /> Inbox · 12 new jobs
      </span>
      <span style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--muted)' }}>
        <WorkspaceIcon name="clock" /> Next search in 3 hours
      </span>
      <span style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--error-ink)' }}>
        <WorkspaceIcon name="circleAlert" /> Last search failed
      </span>
    </div>
  );
}
