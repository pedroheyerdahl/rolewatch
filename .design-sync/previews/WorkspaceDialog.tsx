import { useRef, useState } from 'react';
import { WorkspaceDialog, WorkspaceSelect } from 'rolewatch-web';

export function SkipRole() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [reason, setReason] = useState('pay');
  return (
    <WorkspaceDialog dialogRef={dialog} titleId="decision-title" onClose={() => {}}>
      <form onSubmit={(event) => event.preventDefault()}>
        <h2 id="decision-title">Skip this role?</h2>
        <p>Senior Product Designer, Growth at Northwind Health</p>
        <WorkspaceSelect
          label="Reason (optional)"
          value={reason}
          onChange={setReason}
          options={[
            { value: '', label: 'No reason' },
            { value: 'pay', label: 'Pay below my minimum' },
            { value: 'role', label: 'Not my target role' },
            { value: 'location', label: 'Location does not work for me' },
          ]}
        />
        <div className="dialog-actions">
          <button type="button" className="quiet">Cancel</button>
          <button type="submit">Skip role</button>
        </div>
      </form>
    </WorkspaceDialog>
  );
}
