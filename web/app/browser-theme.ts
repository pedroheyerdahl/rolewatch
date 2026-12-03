export const appearanceModes = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
] as const;

export type Appearance = (typeof appearanceModes)[number]['value'];

export const appearanceKey = 'rolewatch-appearance';

export const restoreAppearance = `try {
  const appearance = localStorage.getItem(${JSON.stringify(appearanceKey)});
  if (appearance === 'light' || appearance === 'dark') document.documentElement.dataset.appearance = appearance;
} catch {}`;
