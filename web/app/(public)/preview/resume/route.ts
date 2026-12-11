import { guestPreviewStep } from '../../../../lib/guest-preview';

export async function POST(request: Request) {
  return guestPreviewStep(request, 'guest-preview/resume', (previewId) => ({
    headers: {
      'content-type': request.headers.get('content-type') ?? '',
      'x-resume-name': request.headers.get('x-resume-name') ?? '',
      ...(previewId && { 'x-preview-id': previewId }),
    },
    body: request.body,
    duplex: 'half',
  }));
}
