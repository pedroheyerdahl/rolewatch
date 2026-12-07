import { useEffect, useRef, useState, type ReactNode } from 'react';
import { JobFacet } from 'rolewatch-web';

const statuses = [
  { value: 'Not applied yet', count: 42 },
  { value: 'Submitted', count: 6 },
  { value: 'Interviewing', count: 2 },
  { value: 'Rejected', count: 0 },
];

const titles = [
  { value: 'Senior Product Designer', count: 14 },
  { value: 'Staff Frontend Engineer', count: 9 },
  { value: 'Engineering Manager', count: 5 },
  { value: 'Product Design Lead', count: 3 },
];

// JobFacet has no `open` prop, so open its <details> once the cell mounts.
function Toolbar({ children, open = false }: { children: ReactNode; open?: boolean }) {
  const cell = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open) cell.current?.querySelector('details.job-facet')?.setAttribute('open', '');
  }, [open]);
  return (
    <div ref={cell} className="jobs-filters" role="group" aria-label="Filter jobs" style={{ minHeight: open ? 260 : undefined, alignItems: 'flex-start' }}>
      {children}
    </div>
  );
}

export function StatusOpen() {
  const [selected, setSelected] = useState(['Submitted', 'Interviewing']);
  return (
    <Toolbar open>
      <JobFacet label="Status" options={statuses} optionsFailed={false} selected={selected} onChange={setSelected} />
    </Toolbar>
  );
}

export function SearchableTitle() {
  const [selected, setSelected] = useState<string[]>([]);
  return (
    <Toolbar open>
      <JobFacet label="Title" options={titles} optionsFailed={false} selected={selected} onChange={setSelected} searchable />
    </Toolbar>
  );
}

export function Closed() {
  return (
    <Toolbar>
      <JobFacet label="Status" options={statuses} optionsFailed={false} selected={[]} onChange={() => {}} />
      <JobFacet label="Location" options={[]} optionsFailed={false} selected={['Remote · Brazil']} onChange={() => {}} />
    </Toolbar>
  );
}

export function OptionsFailed() {
  return (
    <Toolbar open>
      <JobFacet label="Location" optionsFailed selected={[]} onChange={() => {}} />
    </Toolbar>
  );
}
