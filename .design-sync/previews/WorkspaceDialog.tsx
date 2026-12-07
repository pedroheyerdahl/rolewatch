import { useRef } from 'react';
import { WorkspaceDialog } from 'rolewatch-web';

export function SkipRole() {
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <WorkspaceDialog dialogRef={dialog} titleId="decision-title" onClose={() => {}}>
      <form onSubmit={(event) => event.preventDefault()}>
        <h2 id="decision-title">Skip this role?</h2>
        <p>Senior Product Designer, Growth at Northwind Health</p>
        <label>
          Reason (optional)
          <select defaultValue="Pay below my minimum">
            <option value="">No reason</option>
            <option>Pay below my minimum</option>
            <option>Not my target role</option>
            <option>Location does not work for me</option>
          </select>
        </label>
        <div className="dialog-actions">
          <button type="button" className="quiet">Cancel</button>
          <button type="submit">Skip role</button>
        </div>
      </form>
    </WorkspaceDialog>
  );
}
