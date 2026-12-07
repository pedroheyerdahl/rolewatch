'use server';

import { apiOrigin } from '../lib/api-upstream';
import { publicFormAttempt } from '../lib/public-form';

export async function submitProductFeedback(submissionId: string, message: string) {
  if (
    typeof submissionId !== 'string' ||
    submissionId.length !== 36 ||
    typeof message !== 'string' ||
    message.length > 2000
  ) {
    return 'invalid';
  }
  if ((await publicFormAttempt('feedback')).limited) return 'limited';

  const response = await fetch(`${apiOrigin()}/internal/product-feedback`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ submission_id: submissionId, message }),
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  }).catch(() => null);

  if (response?.status === 422) return 'invalid';
  return response?.ok ? 'sent' : 'failed';
}
