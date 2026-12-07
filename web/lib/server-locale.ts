import { cookies } from 'next/headers';
import { localeCookie, readLocale } from './locale';

export async function getLocale() {
  return readLocale((await cookies()).get(localeCookie)?.value) ?? 'en';
}
