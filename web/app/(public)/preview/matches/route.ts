import { guestPreviewStep, prepareGuestPreview } from '../../../../lib/guest-preview';

export const PUT = prepareGuestPreview;

export async function POST(request: Request) {
  const answers = await request.json().catch(() => null);
  return guestPreviewStep(request, 'guest-preview', (previewId) => ({
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ preview_id: previewId, answers }),
  }));
}
