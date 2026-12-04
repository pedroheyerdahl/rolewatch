import { notFound } from 'next/navigation';
import { PilotAdmin } from '../../../components/pilot-admin';
import { pilotEnabled } from '../../../lib/auth-mode';
import { workspaceSession } from '../session';

export default async function AdminPage() {
  if (!pilotEnabled()) notFound();

  const { canAdmin } = await workspaceSession();
  return canAdmin ? (
    <PilotAdmin />
  ) : (
    <div className="panel">
      <h1>Admin</h1>
      <p>This page is only available to the Rolewatch admin.</p>
    </div>
  );
}
