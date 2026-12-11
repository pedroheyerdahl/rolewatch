import { notFound } from 'next/navigation';
import { AdminMatchPasses } from '../../../../components/admin-pipeline';
import { workspaceSession } from '../../session';

export default async function AdminMatchPassesPage() {
  if (!(await workspaceSession()).canAdmin) notFound();

  return <AdminMatchPasses />;
}
