'use client';

import { useRouter } from 'next/navigation';
import { createContext, useContext, useId, type ReactNode } from 'react';
import {
  localeCookieHeader,
  readLocale,
  translate,
  translator,
  type MessageValues,
  type Locale,
  type Messages,
} from '../lib/locale';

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

const pickerMessages = {
  Language: ['Idioma', 'Idioma'],
} as const satisfies Messages;

function rememberLocale(language: string) {
  const locale = readLocale(language);
  if (locale) document.cookie = localeCookieHeader(locale, window.location.protocol === 'https:');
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

export function LanguagePicker() {
  const locale = useLocale();
  const t = useT(pickerMessages);
  const router = useRouter();
  const id = useId();

  return (
    <div className="language-picker">
      <label htmlFor={id}>{t('Language')}</label>
      <select
        id={id}
        value={locale}
        onChange={(event) => {
          rememberLocale(event.target.value);
          router.refresh();
        }}
      >
        <option value="en" lang="en">
          English
        </option>
        <option value="pt-BR" lang="pt-BR">
          Português (Brasil)
        </option>
        <option value="es" lang="es">
          Español
        </option>
      </select>
    </div>
  );
}
