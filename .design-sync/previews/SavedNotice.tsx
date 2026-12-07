import { SavedNotice } from 'rolewatch-web';

export function Schedule() {
  return <SavedNotice>Schedule saved.</SavedNotice>;
}

export function Preferences() {
  return <SavedNotice>Search preferences saved.</SavedNotice>;
}

export function Profile() {
  return (
    <div style={{ maxWidth: 480 }}>
      <SavedNotice>Profile saved. Rolewatch will use your updated experience on the next search.</SavedNotice>
    </div>
  );
}
