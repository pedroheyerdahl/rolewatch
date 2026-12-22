export const appearanceModes = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
] as const;

export type Appearance = (typeof appearanceModes)[number]['value'];

export const appearanceKey = 'rolewatch-appearance';
export const sidebarPreferenceKey = 'rolewatch.workspace.navigation';
export const jobsPerPageKey = 'rolewatch.jobs.per-page';
export const betaNoticeCookie = 'rolewatch-beta-dismissed';

export const restoreBrowserPreferences = `try {
  const appearance = localStorage.getItem(${JSON.stringify(appearanceKey)});
  if (appearance === 'light' || appearance === 'dark') document.documentElement.dataset.appearance = appearance;
  const sidebar = localStorage.getItem(${JSON.stringify(sidebarPreferenceKey)});
  if (sidebar === 'collapsed') document.documentElement.setAttribute('data-sidebar-collapsed', '');
} catch {}`;
