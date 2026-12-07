const paths = {
  shield: 'M12 3 5 6v5c0 4 2.7 7.5 7 10 4.3-2.5 7-6 7-10V6l-7-3Zm-3 9 2 2 4-4',
  person: 'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM5 20v-1a7 7 0 0 1 14 0v1',
  theme: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 3v18',
  logout: 'M11 4H4v16h7m-1-8h11m-4-4 4 4-4 4',
  chevronDown: 'm6 9 6 6 6-6',
  globe:
    'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM2 12h20m-10-10a15 15 0 0 1 0 20 15 15 0 0 1 0-20Z',
  menu: 'M4 6h16M4 12h16M4 18h16',
  close: 'm6 6 12 12M18 6 6 18',
  collapseSidebar: 'M3 5h18v14H3zM9 5v14m7-10-3 3 3 3',
  expandSidebar: 'M3 5h18v14H3zM9 5v14m4-10 3 3-3 3',
  search: 'M21 21l-4.35-4.35M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z',
  filters: 'M3 7h18M3 17h18M8 4v6M16 14v6',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 11v5m0-8h.01',
  back: 'm10 6-6 6 6 6M4 12h16',
  check: 'm5 12 4 4L19 6',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2',
  circleCheck: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-13 0 3 3 5-6',
  circlePause: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM10 8v8m4-8v8',
  circleAlert: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 8v4m0 4h.01',
  circleMinus: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM8 12h8',
  externalLink: 'M13 5h6v6m0-6-8 8m-2-6H5v12h12v-4',
  inbox: 'm3 13 3.5-8h11L21 13v6H3Zm0 0h5l2 3h4l2-3h5',
  applications: 'M4 7h16a1 1 0 0 1 1 1v11H3V8a1 1 0 0 1 1-1Zm4 0V4h8v3m-13 5h18m-10 0v2h2v-2',
  skipped: 'm5 5 10 7-10 7Zm13 0v14',
  screenedOut: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-12-3 6 6m0-6-6 6',
  history: 'M3 12a9 9 0 1 1 2.7 6.4M3 6v6h6m3-5v5l3 2',
  stats: 'M4 19h16M5 15l5-5 4 3 6-8m-5 0h5v5',
  settings:
    'M10 3h4l.7 2.5 1.9 1.1 2.6-.7 2 3.5-1.9 1.8v2.2l1.9 1.8-2 3.5-2.6-.7-1.9 1.1L14 22h-4l-.7-2.9-1.9-1.1-2.6.7-2-3.5 1.9-1.8v-2.2L2.8 9.4l2-3.5 2.6.7 1.9-1.1ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
};

export function WorkspaceIcon({ name }: { name: keyof typeof paths }) {
  return (
    <svg
      className="workspace-icon"
      aria-hidden="true"
      focusable="false"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[name]} />
    </svg>
  );
}
