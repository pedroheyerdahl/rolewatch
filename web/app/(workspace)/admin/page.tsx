import { notFound } from 'next/navigation';
import { PilotAdmin } from '../../../components/pilot-admin';
import { workspaceSession } from '../session';

export default async function AdminPage() {
  if (!(await workspaceSession()).canAdmin) notFound();

  return <PilotAdmin />;
}
