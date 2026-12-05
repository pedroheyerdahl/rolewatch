'use client';

import { useEffect, useState } from 'react';
import { appearanceKey, appearanceModes, type Appearance } from '../lib/browser-preferences';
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
  const [appearance, setAppearance] = useState<Appearance>('system');
  const label = account?.name ?? 'Account';
  const initials = account?.name
    .split(/\s+/)
    .slice(0, 2)
    .map((word) => word[0])
    .join('')
    .toUpperCase();
  const themeLabel = appearanceModes.find(({ value }) => value === appearance)?.label;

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
        <small>Local workspace</small>
      )}
    </div>
  );
  const actions = (
    <>
      <Popup className="account-theme">
        <summary className="account-item">
          <WorkspaceIcon name="theme" />
          Theme
          <span className="account-theme-value">{themeLabel}</span>
          <span className="account-theme-chevron">
            <WorkspaceIcon name="chevronDown" />
          </span>
        </summary>
        <fieldset className="theme-options">
          <legend className="sr-only">Theme</legend>
          {appearanceModes.map(({ value, label }) => (
            <label key={value}>
              <input
                type="radio"
                name="workspace-appearance"
                value={value}
                checked={appearance === value}
                onChange={() => changeAppearance(value)}
              />
              <span>{label}</span>
            </label>
          ))}
        </fieldset>
      </Popup>
      <a className="account-item" href="/contact" target="_blank" rel="noreferrer">
        <WorkspaceIcon name="info" />
        Contact support<span className="sr-only"> (opens in a new tab)</span>
      </a>
      <form className="account-sign-out" action={signOutAction}>
        <button
          type="submit"
          className="account-item"
          disabled={!signOutAction}
          title={signOutAction ? undefined : 'The local workspace has no sign-in session'}
        >
          <WorkspaceIcon name="logout" />
          Log out
        </button>
      </form>
    </>
  );

  if (inDrawer) {
    return (
      <section className="drawer-account" aria-label="Account">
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
      <summary aria-label={account ? `${account.name}, account menu` : 'Account menu'}>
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
