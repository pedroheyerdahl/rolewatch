import { landingPaths } from './public-site';

export type Locale = keyof typeof landingPaths;
export type Messages = Record<string, readonly [portuguese: string, spanish: string]>;
export type MessageValues = Record<string, string | number>;

export const localeCookie = 'rolewatch-locale';
export function readLocale(value?: string): Locale | undefined {
  return value && Object.hasOwn(landingPaths, value) ? (value as Locale) : undefined;
}

export function localeCookieHeader(locale: Locale, secure: boolean) {
  const lifetime = 60 * 60 * 24 * 365;
  return `${localeCookie}=${locale}; Path=/; Max-Age=${lifetime}; SameSite=Lax${secure ? '; Secure' : ''}`;
}

/**
 * Text known only at runtime, such as an API error, falls back to English when it has no entry.
 * Terms that several screens show live in `domain-messages.ts` and are spread into each catalog.
 */
export function translate(
  locale: Locale,
  messages: Messages,
  english: string,
  values?: MessageValues,
) {
  const entry = Object.hasOwn(messages, english) ? messages[english] : undefined;
  const message = (locale === 'en' ? undefined : entry?.[locale === 'pt-BR' ? 0 : 1]) ?? english;
  return values
    ? message.replace(/\{(\w+)\}/g, (placeholder, key: string) =>
        Object.hasOwn(values, key) ? String(values[key]) : placeholder,
      )
    : message;
}

/** Fixed text must have an entry: the build fails on English text missing from `messages`. */
export function translator<M extends Messages>(locale: Locale, messages: M) {
  return (english: keyof M & string, values?: MessageValues) =>
    translate(locale, messages, english, values);
}
