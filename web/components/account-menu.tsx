'use client';

import { useEffect, useState } from 'react';
import { appearanceKey, appearanceModes, type Appearance } from '../lib/browser-preferences';
import { workspaceMessages } from '../lib/workspace-messages';
import { LanguageMenu, useT } from './locale-provider';
import { Popup } from './popup';
import { WorkspaceIcon } from './workspace-icon';

export type WorkspaceAccount = {
  name: string;
  email: string;
  photoUrl: string | null;
};

export function AccountMenu({
  account,
  signOutAction,
  inDrawer = false,
}: {
  account?: WorkspaceAccount;
  signOutAction?: () => Promise<void>;
  inDrawer?: boolean;
}) {
  const t = useT(workspaceMessages);
  const [appearance, setAppearance] = useState<Appearance>('system');
  const label = account?.name ?? t('Account');
  const initials = account?.name
    .split(/\s+/)
    .slice(0, 2)
    .map((word) => word[0])
    .join('')
    .toUpperCase();
  const themeLabel = appearanceModes.find(({ value }) => value === appearance)?.label ?? 'System';

  useEffect(() => {
    const selected = document.documentElement.dataset.appearance;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Read the browser-restored theme after hydration.
    if (selected === 'light' || selected === 'dark') setAppearance(selected);
  }, []);

  function changeAppearance(next: Appearance) {
    setAppearance(next);
    if (next === 'system') {
      document.documentElement.removeAttribute('data-appearance');
    } else {
      document.documentElement.setAttribute('data-appearance', next);
    }
    try {
      localStorage.setItem(appearanceKey, next);
    } catch {
      // The current page still honors the selection when browser storage is unavailable.
    }
  }

  const avatar = (
    <span className="account-avatar" aria-hidden="true">
      {initials || <WorkspaceIcon name="person" />}
      {account?.photoUrl && (
        // eslint-disable-next-line @next/next/no-img-element -- Load the identity provider's avatar directly with no referrer.
        <img
          src={account.photoUrl}
          alt=""
          referrerPolicy="no-referrer"
          onError={(event) => {
            event.currentTarget.hidden = true;
          }}
        />
      )}
    </span>
  );
  const identity = (
    <div className="account-identity">
      <strong>{label}</strong>
      {account ? (
        account.email !== label && <small>{account.email}</small>
      ) : (
        <small>{t('Local workspace')}</small>
      )}
    </div>
  );
  const actions = (
    <>
      <Popup className="account-theme">
        <summary className="account-item">
          <WorkspaceIcon name="theme" />
          {t('Theme')}
          <span className="account-setting-value">{t(themeLabel)}</span>
          <span className="account-setting-chevron">
            <WorkspaceIcon name="chevronDown" />
          </span>
        </summary>
        <fieldset className="theme-options">
          <legend className="sr-only">{t('Theme')}</legend>
          {appearanceModes.map(({ value, label }) => (
            <label key={value}>
              <input
                type="radio"
                name="workspace-appearance"
                value={value}
                checked={appearance === value}
                onChange={() => changeAppearance(value)}
              />
              <span>{t(label)}</span>
            </label>
          ))}
        </fieldset>
      </Popup>
      <a className="account-item" href="/contact" target="_blank" rel="noreferrer">
        <WorkspaceIcon name="info" />
        {t('Contact support')}
        <span className="sr-only">{t(' (opens in a new tab)')}</span>
      </a>
      <LanguageMenu account />
      <form className="account-sign-out" action={signOutAction}>
        <button
          type="submit"
          className="account-item"
          disabled={!signOutAction}
          title={signOutAction ? undefined : t('The local workspace has no sign-in session')}
        >
          <WorkspaceIcon name="logout" />
          {t('Log out')}
        </button>
      </form>
    </>
  );

  if (inDrawer) {
    return (
      <section className="drawer-account" aria-label={t('Account')}>
        <div className="drawer-account-profile">
          {avatar}
          {identity}
        </div>
        {actions}
      </section>
    );
  }

  return (
    <Popup className="account-menu">
      <summary
        aria-label={account ? t('{name}, account menu', { name: account.name }) : t('Account menu')}
      >
        {avatar}
        <span className="account-trigger-name">{label}</span>
        <span className="account-trigger-chevron">
          <WorkspaceIcon name="chevronDown" />
        </span>
      </summary>
      <div className="popup-panel account-panel">
        {identity}
        {actions}
      </div>
    </Popup>
  );
}
