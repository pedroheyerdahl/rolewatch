import { workspaceHref } from '../workspace-link';
import { notFound, redirect } from 'next/navigation';
import { pilotEnabled } from '../../auth-mode';

export const dynamic = 'force-dynamic';

export default function AdminEntry() {
  if (!pilotEnabled()) notFound();
  redirect(workspaceHref('admin'));
}
