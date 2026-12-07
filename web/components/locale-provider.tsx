'use client';

import { useRouter } from 'next/navigation';
import { createContext, useContext, useId, type KeyboardEvent, type ReactNode } from 'react';
import {
  localeCookieHeader,
  readLocale,
  translate,
  translator,
  type MessageValues,
  type Locale,
  type Messages,
} from '../lib/locale';
import { landingPaths } from '../lib/public-site';
import { Popup } from './popup';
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

function useSetLocale() {
  const router = useRouter();
  return (language: string) => {
    rememberLocale(language);
    router.refresh();
  };
}

export function LanguageLink({
  href,
  language,
  children,
  current,
}: {
  href: string;
  language: string;
  children: ReactNode;
  current?: boolean;
}) {
  return (
    <a
      href={href}
      hrefLang={language}
      lang={language}
      aria-current={current ? 'page' : undefined}
      onClick={() => rememberLocale(language)}
    >
      {children}
    </a>
  );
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

const languages = Object.keys(languageNames) as Locale[];

export function LanguageMenu({ landingQuery }: { landingQuery?: string }) {
  const onLanding = landingQuery !== undefined;
  const locale = useLocale();
  const t = useT(languageMessages);
  const setLocale = useSetLocale();

  return (
    <Popup
      className={onLanding ? 'language-switch' : 'account-language'}
      onKeyDown={navigateLanguageOptions}
    >
      <summary
        className={onLanding ? undefined : 'account-item'}
        aria-label={onLanding ? t('Language') : undefined}
      >
        <WorkspaceIcon name="globe" />
        {!onLanding && (
          <>
            <span className="account-language-label">
              {t('Language')}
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
      <ul className={onLanding ? 'popup-panel language-options' : 'language-options'}>
        {languages.map((language) => {
          const label = (
            <>
              <svg className="language-flag" aria-hidden="true" focusable="false">
                <use href={`/landing/language-flags.svg#${language}`} />
              </svg>
              {languageNames[language]}
            </>
          );
          return (
            <li key={language}>
              {onLanding ? (
                <LanguageLink
                  href={`${landingPaths[language]}${landingQuery}`}
                  language={language}
                  current={language === locale}
                >
                  {label}
                </LanguageLink>
              ) : (
                <button
                  type="button"
                  lang={language}
                  aria-current={language === locale || undefined}
                  onClick={() => setLocale(language)}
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

export function LanguagePicker() {
  const locale = useLocale();
  const t = useT(languageMessages);
  const setLocale = useSetLocale();
  const id = useId();

  return (
    <div className="language-picker">
      <label htmlFor={id}>{t('Language')}</label>
      <select id={id} value={locale} onChange={(event) => setLocale(event.target.value)}>
        {languages.map((language) => (
          <option key={language} value={language} lang={language}>
            {language === 'pt-BR' ? `${languageNames[language]} (Brasil)` : languageNames[language]}
          </option>
        ))}
      </select>
    </div>
  );
}
