'use client';

import { useRouter } from 'next/navigation';
import { createContext, useContext, type KeyboardEvent, type ReactNode } from 'react';
import {
  localeCookieHeader,
  readLocale,
  translate,
  translator,
  type MessageValues,
  type Locale,
  type Messages,
} from '../lib/locale';
import { closePopup, Popup } from './popup';
import { WorkspaceIcon } from './workspace-icon';

const languageNames = {
  en: 'English',
  'pt-BR': 'Português',
  es: 'Español',
} as const satisfies Record<Locale, string>;

const languageMessages = {
  Language: ['Idioma', 'Idioma'],
} as const satisfies Messages;

const LocaleContext = createContext<Locale>('en');

export function LocaleProvider({ locale, children }: { locale: Locale; children: ReactNode }) {
  return <LocaleContext.Provider value={locale}>{children}</LocaleContext.Provider>;
}

export function useLocale() {
  return useContext(LocaleContext);
}

export function useT<M extends Messages>(messages: M) {
  return translator(useLocale(), messages);
}

/** For text known only at runtime, such as server data. Text missing from `messages` stays in English. */
export function useTranslateText(messages: Messages) {
  const locale = useLocale();
  return (text: string, values?: MessageValues) => translate(locale, messages, text, values);
}

function rememberLocale(language: string) {
  const locale = readLocale(language);
  if (locale) document.cookie = localeCookieHeader(locale, window.location.protocol === 'https:');
}

function navigateLanguageOptions(event: KeyboardEvent<HTMLDetailsElement>) {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
  event.preventDefault();

  const disclosure = event.currentTarget;
  disclosure.open = true;
  const options = Array.from(disclosure.querySelectorAll<HTMLElement>('li > a, li > button'));
  const current = options.findIndex((option) => option === event.target);
  const next =
    event.key === 'ArrowDown'
      ? (options[current + 1] ?? options[0])
      : (options[current - 1] ?? options.at(-1));
  next?.focus();
}

const languages = Object.keys(languageNames);

export function LanguageMenu({
  account,
  links,
}: { account: true; links?: never } | { account?: never; links?: Record<string, string> }) {
  const router = useRouter();
  const locale = useLocale();
  const languageLabel = translate(locale, languageMessages, 'Language');
  const options = links
    ? Object.keys({ ...languageNames, ...links }).filter((language) => links[language])
    : languages;

  return (
    <Popup
      className={account ? 'account-language' : 'language-switch'}
      onKeyDown={navigateLanguageOptions}
    >
      <summary
        className={account ? 'account-item' : undefined}
        aria-label={account ? undefined : languageLabel}
      >
        <WorkspaceIcon name="globe" />
        {account && (
          <>
            <span className="account-language-label">
              {languageLabel}
              <span className="account-setting-value" lang={locale}>
                {languageNames[locale]}
              </span>
            </span>
            <span className="account-setting-chevron">
              <WorkspaceIcon name="chevronDown" />
            </span>
          </>
        )}
      </summary>
      <ul className={account ? 'language-options' : 'popup-panel language-options'}>
        {options.map((language) => {
          const href = links?.[language];
          const supportedLocale = readLocale(language);
          const label = (
            <>
              {supportedLocale && (
                <svg className="language-flag" aria-hidden="true" focusable="false">
                  <use href={`/landing/language-flags.svg#${supportedLocale}`} />
                </svg>
              )}
              {supportedLocale
                ? languageNames[supportedLocale]
                : new Intl.DisplayNames(language, { type: 'language' }).of(language)}
            </>
          );
          return (
            <li key={language}>
              {href ? (
                <a
                  href={href}
                  hrefLang={language}
                  lang={language}
                  aria-current={language === locale ? 'page' : undefined}
                  onClick={() => rememberLocale(language)}
                >
                  {label}
                </a>
              ) : (
                <button
                  type="button"
                  lang={language}
                  aria-current={language === locale || undefined}
                  onClick={(event) => {
                    if (!account) closePopup(event.currentTarget.closest('details'));
                    rememberLocale(language);
                    router.refresh();
                  }}
                >
                  {label}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </Popup>
  );
}
