import { useState } from 'react';
import { WorkspaceSelect } from 'rolewatch-web';

export function SortOrder() {
  const [value, setValue] = useState('recommended');
  return (
    <WorkspaceSelect
      label="Sort"
      value={value}
      onChange={setValue}
      options={[
        { value: 'recommended', label: 'Recommended' },
        { value: 'newest', label: 'Recent' },
      ]}
    />
  );
}
