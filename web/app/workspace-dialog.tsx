import { useEffect, type ReactNode, type RefObject } from 'react';

export function WorkspaceDialog({
  dialogRef,
  titleId,
  children,
  className,
  busy,
  onClose,
}: {
  dialogRef: RefObject<HTMLDialogElement | null>;
  titleId: string;
  children: ReactNode;
  className?: string;
  busy?: boolean;
  onClose: () => void;
}) {
  useEffect(() => {
    if (!dialogRef.current?.open) dialogRef.current?.showModal();
  }, [dialogRef]);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      className={className ? `workspace-dialog ${className}` : 'workspace-dialog'}
      onClose={onClose}
      onCancel={(event) => {
        if (busy) event.preventDefault();
      }}
    >
      {children}
    </dialog>
  );
}
