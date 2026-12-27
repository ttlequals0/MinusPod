import { useId, useRef, useState } from 'react';
import { ApiError, apiRequest, getErrorMessage } from '../api/client';
import { Modal, ConfirmModal, dialogFooterBtn } from './Modal';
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
  replace: 'Deletes your own patterns not in the file.',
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
  const fieldId = useId();
  const titleId = `${fieldId}-title`;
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
      setResult({ error: 'Pick a JSON file first.' });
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
      setResult({ error: getErrorMessage(e, 'Could not import patterns.'), rejected: body?.rejected });
      setConfirmReplace(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Modal
        ariaLabelledBy={titleId}
        onClose={onClose}
        closeDisabled={busy}
        closeOnEscape={!busy}
        panelClassName="w-full max-w-md text-card-foreground"
        header={(
          <div className="min-w-0">
            <h2 id={titleId} className="text-lg font-semibold">Import patterns</h2>
            <p id={`${fieldId}-file-help`} className="mt-1 text-sm text-muted-foreground">
              Upload a JSON file exported from MinusPod, or a single AdSieve pattern JSON.
            </p>
          </div>
        )}
        footer={(
          <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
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
                className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
              >
                {busy ? 'Importing...' : 'Import'}
              </button>
            </DemoDisabled>
          </div>
        )}
      >
        <div className="p-4 space-y-4">
          <div>
            <label htmlFor="pattern-import-file" className="block text-sm font-medium mb-2">Pattern JSON file</label>
            <input
              id="pattern-import-file"
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              disabled={busy}
              className={fileInputBase}
              aria-describedby={`${fieldId}-file-help`}
            />
          </div>

          <div>
            <label htmlFor="pattern-import-mode" className="block text-sm font-medium mb-1">Mode</label>
            <select
              id="pattern-import-mode"
              className={`w-full ${selectBase}`}
              value={mode}
              onChange={(e) => setMode(e.target.value as ImportMode)}
              disabled={busy}
              aria-describedby={`${fieldId}-mode-help`}
            >
              <option value="supplement">Supplement: add missing</option>
              <option value="merge">Merge: update and add</option>
              <option value="replace">Replace: keep file only</option>
            </select>
            <p id={`${fieldId}-mode-help`} className="text-xs text-muted-foreground mt-1">{MODE_HELP[mode]}</p>
          </div>

          {result && (
            <div role={result.error ? 'alert' : 'status'} className="text-sm">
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
        </div>
      </Modal>
      {confirmReplace && <ConfirmModal title="Delete patterns that are not in the file?" confirmLabel="Delete and import" busyLabel="Importing..." pending={busy}
        onCancel={() => setConfirmReplace(false)} onConfirm={() => void handleImport(true)}>
        <ul className="list-disc space-y-1 pl-5">
          <li>Your own patterns not in the file are deleted with their fingerprints, including disabled ones. AdSieve patterns are kept.</li>
          <li>A pattern whose text or sponsor was changed in the file counts as a new pattern.</li>
          <li>Unchanged patterns keep their fingerprints and corrections.</li>
        </ul>
      </ConfirmModal>}
    </>
  );
}
