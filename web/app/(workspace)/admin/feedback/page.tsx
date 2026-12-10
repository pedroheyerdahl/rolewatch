import { notFound } from 'next/navigation';
import { AdminFeedbackInbox } from '../../../../components/admin-feedback';
import { workspaceSession } from '../../session';

export default async function AdminFeedbackPage() {
  if (!(await workspaceSession()).canAdmin) notFound();

  return <AdminFeedbackInbox />;
}
