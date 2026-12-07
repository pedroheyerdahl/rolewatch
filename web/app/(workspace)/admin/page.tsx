import { translate } from '../../../lib/locale';
import { getLocale } from '../../../lib/server-locale';
import { workspaceMessages } from '../../../lib/workspace-messages';
import { notFound } from 'next/navigation';
import { PilotAdmin } from '../../../components/pilot-admin';
import { pilotEnabled } from '../../../lib/auth-mode';
import { workspaceSession } from '../session';

export default async function AdminPage() {
  if (!pilotEnabled()) notFound();

  const { canAdmin } = await workspaceSession();
  const locale = await getLocale();
  return canAdmin ? (
    <PilotAdmin />
  ) : (
    <div className="panel">
      <h1>{translate(locale, workspaceMessages, 'Admin')}</h1>
      <p>
        {translate(
          locale,
          workspaceMessages,
          'This page is only available to the Rolewatch admin.',
        )}
      </p>
    </div>
  );
}
