import { pilotEnabled } from '../auth-mode';
import WorkspaceApp from './workspace';

export const dynamic = 'force-dynamic';

export default function Home() {
  return <WorkspaceApp pilot={pilotEnabled()} />;
}
