import { notFound } from 'next/navigation';
import { AdminCrawls } from '../../../../components/admin-pipeline';
import { workspaceSession } from '../../session';

export default async function AdminCrawlsPage() {
  if (!(await workspaceSession()).canAdmin) notFound();

  return <AdminCrawls />;
}
