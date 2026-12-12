import { isIP } from 'node:net';
import { headers } from 'next/headers';

const requestsByIp = new Map<string, number>();
let requestWindow = 0;

export async function publicFormAttempt(form: 'invite' | 'signup' | 'feedback' | 'preview') {
  const requestHeaders = await headers();
  const address = requestHeaders.get('x-real-ip') ?? '';
  const ipAddress = isIP(address) ? address : undefined;
  const userAgent = requestHeaders.get('user-agent') ?? undefined;
  if (!ipAddress || !process.env.RAILWAY_ENVIRONMENT_ID) {
    return { ipAddress, userAgent, limited: false };
  }
  const hour = Math.floor(Date.now() / 3_600_000);
  if (hour !== requestWindow) {
    requestsByIp.clear();
    requestWindow = hour;
  }
  const key = `${form}:${ipAddress}`;
  const attempts = requestsByIp.get(key) ?? 0;
  if (attempts < 10) requestsByIp.set(key, attempts + 1);
  return { ipAddress, userAgent, limited: attempts >= 10 };
}
