import { notFound } from 'next/navigation';
import { AdminFeedbackInbox } from '../../../../components/admin-feedback';
import { pilotEnabled } from '../../../../lib/auth-mode';
import { workspaceSession } from '../../session';

export default async function AdminFeedbackPage() {
  if (!pilotEnabled() || !(await workspaceSession()).canAdmin) notFound();

  return <AdminFeedbackInbox />;
}
