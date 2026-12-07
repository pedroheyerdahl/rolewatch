import { useEffect, useRef, type ReactNode } from 'react';
import { Popup, WorkspaceIcon } from 'rolewatch-web';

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
  return (
    <Opened height={250}>
      <div className="jobs-filters">
        <Popup className="more-filters">
          <summary aria-label="Filters, 1 selected">
            <WorkspaceIcon name="filters" /> Filters
            <span className="filter-count" aria-hidden="true">1</span>
          </summary>
          <div className="popup-panel filter-options">
            <label className="filter-field">
              Work eligibility
              <select defaultValue="eligible">
                <option value="">Any eligibility</option>
                <option value="eligible">Eligible location</option>
              </select>
            </label>
            <label className="filter-field">
              Pay disclosure
              <select defaultValue="">
                <option value="">Any pay</option>
                <option value="published">Published pay</option>
              </select>
            </label>
          </div>
        </Popup>
      </div>
    </Opened>
  );
}
