import { useId, useRef, useState } from 'react';
import { ApiError, apiRequest, getErrorMessage } from '../api/client';
import { Modal, ConfirmModal, dialogFooterBtn } from './Modal';
import CloseButton from './CloseButton';
import { btnOutline, btnPrimary } from './buttonStyles';
import { fileInputBase, selectBase } from './fieldStyles';
import { DemoDisabled } from './DemoDisabled';

interface Props {
  open: boolean;
  onClose: () => void;
  onComplete: () => void;
}

interface RowNotes { index: number; reasons: string[] }

type ImportMode = 'merge' | 'replace' | 'supplement';

const MODE_HELP: Record<ImportMode, string> = {
  supplement: 'Adds patterns you do not have. Stored patterns are left alone.',
  merge: 'Updates identical patterns and adds the rest.',
  replace: 'Deletes patterns that are not in the file. Identical patterns are kept.',
};

function RowNoteList({ label, notes, tone }: { label: string; notes?: RowNotes[]; tone: string }) {
  const headingId = useId();
  if (!notes?.length) return null;
  return (
    <div className="mt-3">
      <p id={headingId} className="font-medium">{label} ({notes.length})</p>
      <ul aria-labelledby={headingId} className="mt-1 max-h-40 overflow-y-auto space-y-1 text-xs text-muted-foreground">
        {notes.map((r) => (
          <li key={r.index} className={`border-l-2 ${tone} pl-2`}>
            Row {r.index + 1}: {r.reasons.join('; ')}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function PatternImportDialog({ open, onClose, onComplete }: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [mode, setMode] = useState<ImportMode>('supplement');
  const [busy, setBusy] = useState(false);
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [result, setResult] = useState<{
    imported?: number;
    updated?: number;
    skipped?: number;
    kept?: number;
    deleted?: number;
    replaced?: boolean;
    rejected?: RowNotes[];
    warnings?: RowNotes[];
    error?: string;
  } | null>(null);

  if (!open) return null;

  async function handleImport(confirmed = false) {
    setResult(null);
    const file = fileRef.current?.files?.[0];
    if (!file) {
      setResult({ error: 'Please pick a JSON file first.' });
      return;
    }
    if (mode === 'replace' && !confirmed) { setConfirmReplace(true); return; }
    setBusy(true);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const body =
        Array.isArray(parsed)
          ? { patterns: parsed, mode }
          : Array.isArray(parsed?.patterns)
            ? { ...parsed, mode }
            : { patterns: [parsed], mode };
      const res = await apiRequest<{
        imported: number;
        updated: number;
        skipped: number;
        kept: number;
        deleted: number;
        rejected: RowNotes[];
        warnings: RowNotes[];
      }>('/patterns/import', { method: 'POST', body });
      setResult({ ...res, replaced: mode === 'replace' });
      setConfirmReplace(false);
      onComplete();
    } catch (e) {
      const body = e instanceof ApiError ? (e.body as { rejected?: RowNotes[] } | null) : null;
      setResult({ error: getErrorMessage(e, 'Import failed'), rejected: body?.rejected });
      setConfirmReplace(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal ariaLabel="Import patterns" onClose={onClose} closeOnEscape={!busy} panelClassName="w-full max-w-md p-6 text-card-foreground">
      <div className="flex items-start justify-between gap-3 mb-2">
        <h2 className="text-lg font-semibold">Import patterns</h2>
        <CloseButton onClick={onClose} label="Close dialog" />
      </div>
      <p id="pattern-import-file-help" className="text-sm text-muted-foreground mb-4">
        Upload a JSON file exported from MinusPod, or a single community-pattern JSON.
      </p>

      <label htmlFor="pattern-import-file" className="block text-sm font-medium mb-2">Pattern JSON file</label>
      <input
        id="pattern-import-file"
        ref={fileRef}
        type="file"
        accept="application/json,.json"
        disabled={busy}
        className={`mb-4 ${fileInputBase}`}
        aria-describedby="pattern-import-file-help"
      />

      <div className="mb-4">
        <label htmlFor="pattern-import-mode" className="block text-sm font-medium mb-1">Mode</label>
        <select
          id="pattern-import-mode"
          className={`w-full ${selectBase}`}
          value={mode}
          onChange={(e) => setMode(e.target.value as ImportMode)}
          disabled={busy}
          aria-describedby="pattern-import-mode-help"
        >
          <option value="supplement">Supplement: add missing</option>
          <option value="merge">Merge: update and add</option>
          <option value="replace">Replace: keep file only</option>
        </select>
        <p id="pattern-import-mode-help" className="text-xs text-muted-foreground mt-1">{MODE_HELP[mode]}</p>
      </div>

      {result && (
        <div role={result.error ? 'alert' : 'status'} className="text-sm mb-4">
          {result.error ? (
            <p className="text-destructive">{result.error}</p>
          ) : (
            <p>
              Imported {result.imported ?? 0}, updated {result.updated ?? 0},
              skipped {result.skipped ?? 0}, refused {result.rejected?.length ?? 0}
              {result.replaced && <>, kept {result.kept ?? 0}, deleted {result.deleted ?? 0}</>}.
            </p>
          )}
          <RowNoteList label="Refused" notes={result.rejected} tone="border-destructive" />
          <RowNoteList label="Imported with a note" notes={result.warnings} tone="border-warning" />
        </div>
      )}

      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={onClose}
          className={`${dialogFooterBtn} ${btnOutline}`}
          disabled={busy}
        >
          Close
        </button>
        <DemoDisabled>
          <button
            type="button"
            onClick={() => void handleImport()}
            disabled={busy}
            className={`${dialogFooterBtn} ${btnPrimary}`}
          >
            {busy ? 'Importing...' : 'Import'}
          </button>
        </DemoDisabled>
      </div>
      {confirmReplace && <ConfirmModal title="Delete patterns that are not in the file?" confirmLabel="Delete and import" busyLabel="Importing..." pending={busy}
        onCancel={() => setConfirmReplace(false)} onConfirm={() => void handleImport(true)}>
        <ul className="list-disc space-y-1 pl-5">
          <li>Patterns not in the file are deleted with their audio fingerprints, including disabled patterns if the export left them out.</li>
          <li>A pattern whose text or sponsor was changed in the file counts as a new pattern.</li>
          <li>Unchanged patterns keep their fingerprints and corrections.</li>
        </ul>
        {result?.error && <p role="alert" className="text-destructive">{result.error}</p>}
      </ConfirmModal>}
    </Modal>
  );
}
