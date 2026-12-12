'use client';

import { useId, useState } from 'react';
import type { Messages } from '../lib/locale';
import { useT } from './locale-provider';
import './resume-dropzone.css';

const resumeTypes = new Map([
  ['pdf', 'application/pdf'],
  ['docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  ['txt', 'text/plain'],
]);
const accept = Array.from(resumeTypes, ([extension, mime]) => `.${extension},${mime}`).join(',');

export const resumeDropzoneMessages = {
  'Choose another résumé': ['Escolher outro currículo', 'Elegir otro currículum'],
  'Choose résumé': ['Escolher currículo', 'Elegir currículum'],
  'or drop it here': ['ou solte aqui', 'o suéltalo aquí'],
  'PDF with selectable text, DOCX, or TXT · 5 MB max': [
    'PDF com texto selecionável, DOCX ou TXT · máximo de 5 MB',
    'PDF con texto seleccionable, DOCX o TXT · máximo de 5 MB',
  ],
  'Choose one PDF, DOCX, or TXT file.': [
    'Escolha um arquivo PDF, DOCX ou TXT.',
    'Elige un archivo PDF, DOCX o TXT.',
  ],
} as const satisfies Messages;

export type ResumeFile = { file: File; contentType: string };
/** The dropzone's own refusal. Callers keep this English key and translate it when they render, so it follows a language change. */
export type ResumeFileError = 'Choose one PDF, DOCX, or TXT file.';

/** Picks one résumé file by click or drop. `onError` gets the untranslated message for a file it refuses. */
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
  onError: (message: ResumeFileError) => void;
}) {
  const t = useT(resumeDropzoneMessages);
  const fileTypesId = useId();
  const [dragging, setDragging] = useState(false);
  const label = selected ? t('Choose another résumé') : t('Choose résumé');

  function choose(files: FileList) {
    const file = files[0];
    if (disabled || !file) return;
    const dot = file.name.lastIndexOf('.');
    const contentType =
      dot >= 0 ? resumeTypes.get(file.name.slice(dot + 1).toLowerCase()) : undefined;
    if (files.length > 1 || !contentType) return onError('Choose one PDF, DOCX, or TXT file.');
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
        {label} <span>{t('or drop it here')}</span>
      </strong>
      <span id={fileTypesId}>{t('PDF with selectable text, DOCX, or TXT · 5 MB max')}</span>
    </label>
  );
}
