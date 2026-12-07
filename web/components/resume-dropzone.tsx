'use client';

import { useId, useState } from 'react';
import './resume-dropzone.css';

const resumeTypes = new Map([
  ['pdf', 'application/pdf'],
  ['docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  ['txt', 'text/plain'],
]);
const accept = Array.from(resumeTypes, ([extension, mime]) => `.${extension},${mime}`).join(',');

export type ResumeFile = { file: File; contentType: string };

export function ResumeDropzone({
  disabled,
  selected,
  describedBy,
  onSelect,
  onError,
}: {
  disabled: boolean;
  selected: boolean;
  describedBy: string;
  onSelect: (selection: ResumeFile) => void;
  onError: (message: string) => void;
}) {
  const fileTypesId = useId();
  const [dragging, setDragging] = useState(false);
  const label = selected ? 'Choose another résumé' : 'Choose résumé';

  function choose(files: FileList) {
    const file = files[0];
    if (disabled || !file) return;
    const extension = file.name.match(/\.([^.]+)$/)?.[1].toLowerCase() ?? '';
    const contentType = resumeTypes.get(extension);
    if (files.length > 1 || !contentType) return onError('Choose one PDF, DOCX, or TXT file.');
    if (file.size === 0) return onError('This file is empty. Choose another résumé.');
    if (file.size > 5 * 1024 * 1024) return onError('Choose a résumé that’s 5 MB or smaller.');
    onSelect({ file, contentType });
  }

  return (
    <label
      className="resume-dropzone"
      data-dragging={dragging && !disabled}
      onDragOver={(event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = disabled ? 'none' : 'copy';
        if (!disabled) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => {
        event.preventDefault();
        setDragging(false);
        choose(event.dataTransfer.files);
      }}
    >
      <input
        className="sr-only"
        type="file"
        aria-label={label}
        accept={accept}
        disabled={disabled}
        aria-describedby={`${fileTypesId} ${describedBy}`}
        onChange={(event) => {
          if (event.currentTarget.files) choose(event.currentTarget.files);
          event.currentTarget.value = '';
        }}
      />
      <span className="resume-upload-mark" aria-hidden="true">
        ↑
      </span>
      <strong>
        {label} <span>or drop it here</span>
      </strong>
      <span id={fileTypesId}>PDF with selectable text, DOCX, or TXT · 5 MB max</span>
    </label>
  );
}
