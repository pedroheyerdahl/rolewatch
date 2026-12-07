import { translator } from '../../../lib/locale';
import { getLocale } from '../../../lib/server-locale';
import { workspaceMessages } from '../../../lib/workspace-messages';
import { ScreeningFeedback } from '../../../components/screening-feedback';

export default async function FeedbackPage() {
  const locale = await getLocale();
  return (
    <>
      <header className="app-toolbar">
        <h1>{translator(locale, workspaceMessages)('Screening feedback')}</h1>
      </header>
      <ScreeningFeedback />
    </>
  );
}
