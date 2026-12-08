import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Popup, WorkspaceIcon, WorkspaceSelect } from 'rolewatch-web';

// Popup has no `open` prop, so open the <details> once the cell mounts.
function Opened({ children, height }: { children: ReactNode; height: number }) {
  const cell = useRef<HTMLDivElement>(null);
  useEffect(() => {
    cell.current?.querySelector('details')?.setAttribute('open', '');
  }, []);
  return (
    <div ref={cell} style={{ minHeight: height }}>
      {children}
    </div>
  );
}

function CompanyMenu() {
  return (
    <div className="application-actions" style={{ margin: 0 }}>
    <Popup className="job-company-menu">
      <summary aria-label="Company actions for Northwind Health">
        Company <WorkspaceIcon name="chevronDown" />
      </summary>
      <div className="popup-panel">
        <button type="button">Prefer Northwind Health</button>
        <button type="button">Hide Northwind Health</button>
      </div>
    </Popup>
    </div>
  );
}

export function CompanyMenuOpen() {
  return (
    <Opened height={150}>
      <CompanyMenu />
    </Opened>
  );
}

export function CompanyMenuClosed() {
  return <CompanyMenu />;
}

export function FiltersMenuOpen() {
  const [eligibility, setEligibility] = useState('eligible');
  const [pay, setPay] = useState('');
  return (
    <Opened height={250}>
      <div className="jobs-filters">
        <Popup className="more-filters">
          <summary aria-label="Filters, 1 selected">
            <WorkspaceIcon name="filters" /> Filters
            <span className="filter-count" aria-hidden="true">1</span>
          </summary>
          <div className="popup-panel filter-options">
            <WorkspaceSelect
              className="filter-field"
              label="Work eligibility"
              value={eligibility}
              onChange={setEligibility}
              options={[
                { value: '', label: 'Any eligibility' },
                { value: 'eligible', label: 'Eligible location' },
              ]}
            />
            <WorkspaceSelect
              className="filter-field"
              label="Pay disclosure"
              value={pay}
              onChange={setPay}
              options={[
                { value: '', label: 'Any pay' },
                { value: 'published', label: 'Published pay' },
              ]}
            />
          </div>
        </Popup>
      </div>
    </Opened>
  );
}
