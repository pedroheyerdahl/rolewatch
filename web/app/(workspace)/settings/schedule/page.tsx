import Link from 'next/link';
import { getLocale } from '../../../../lib/server-locale';
import { translator } from '../../../../lib/locale';
import { settingsMessages } from '../../../../lib/settings-messages';
import { SearchSchedule } from '../../../../components/search-schedule';
import { SettingsHeader } from '../../../../components/workspace';

export default async function SchedulePage() {
  const locale = await getLocale();
  return (
    <>
      <SettingsHeader />
      <SearchSchedule />
      <Link href="/runs">{translator(locale, settingsMessages)('View search runs')}</Link>
    </>
  );
}
