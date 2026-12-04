import Link from 'next/link';
import { SearchSchedule } from '../../../../components/search-schedule';
import { SettingsHeader } from '../../../../components/workspace';

export default function SchedulePage() {
  return (
    <>
      <SettingsHeader />
      <SearchSchedule />
      <Link href="/runs">View search runs</Link>
    </>
  );
}
