import { withAuth } from '@workos-inc/authkit-nextjs';
import {
  claimGuestPreview,
  guestPreviewStep,
  prepareGuestPreview,
} from '../../../../lib/guest-preview';
import { previewRevision } from '../../../../lib/public-site';

export const PUT = prepareGuestPreview;

export async function POST(request: Request) {
  const match = await request.json().catch(() => null);
  return guestPreviewStep(request, 'guest-preview', (previewId) => ({
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ ...match, preview_id: previewId }),
  }));
}

export async function PATCH(request: Request) {
  const { accessToken } = await withAuth();
  if (!accessToken) return new Response(null, { status: 401 });
  const revision = previewRevision((await request.json().catch(() => null))?.revision);
  if (!revision) return new Response(null, { status: 422 });
  return Response.json({ claimed: await claimGuestPreview(accessToken, revision) });
}
