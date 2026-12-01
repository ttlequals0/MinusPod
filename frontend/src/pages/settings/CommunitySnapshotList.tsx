import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import { btnBase, btnSecondary } from '../../components/buttonStyles';
import { subHeading } from '../../components/pageStyles';
import { getErrorMessage } from '../../api/client';
import { getCommunitySnapshots, restoreCommunitySnapshot, type CommunitySnapshot } from '../../api/community';
import { formatDateTime } from '../../utils/format';

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

function CommunitySnapshotList() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['communitySnapshots'], queryFn: getCommunitySnapshots });
  const [target, setTarget] = useState<CommunitySnapshot | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const restore = useMutation({
    mutationFn: (id: number) => restoreCommunitySnapshot(id),
    onSuccess: (r) => {
      const newId = r.reinsertedNewId ? ` (${r.reinsertedNewId} under a new id)` : '';
      setResult({
        ok: true,
        text: `Restored ${plural(r.restored, 'pattern')} in place. Added back ${plural(r.reinserted, 'removed pattern')}${newId}. `
          + `Removed ${plural(r.removed, 'pattern')} the sync added. Left ${plural(r.skippedProtected, 'protected pattern')} as ${r.skippedProtected === 1 ? 'it was' : 'they were'}.`,
      });
      setTarget(null);
      for (const key of ['patterns', 'patternStats', 'communitySync', 'communitySnapshots']) {
        qc.invalidateQueries({ queryKey: [key] });
      }
    },
    onError: (e: unknown) => {
      setResult({ ok: false, text: getErrorMessage(e, 'Could not restore the snapshot.') });
      setTarget(null);
    },
  });

  const snapshots = data?.snapshots ?? [];
  if (snapshots.length === 0) return null;

  return (
    <div className="pt-3 border-t border-border space-y-2">
      <h4 className={subHeading}>Sync history</h4>
      <p className="text-sm text-muted-foreground">
        A copy of the synced patterns is saved before each sync that changes them. Restoring one undoes that sync.
      </p>
      <ul className="space-y-2">
        {snapshots.map((snap) => (
          <li key={snap.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-3 py-2">
            <div className="text-sm min-w-0">
              <div className="font-medium text-foreground">{formatDateTime(snap.takenAt)}</div>
              <div className="text-muted-foreground">
                {plural(snap.patternCount, 'pattern')}{snap.cursor ? `, manifest ${snap.cursor}` : ''}
              </div>
            </div>
            <DemoDisabled>
              <button
                type="button"
                onClick={() => { setResult(null); setTarget(snap); }}
                className={`${btnBase} ${btnSecondary}`}
                aria-label={`Restore the snapshot from ${formatDateTime(snap.takenAt)}`}
              >
                Restore
              </button>
            </DemoDisabled>
          </li>
        ))}
      </ul>
      <p role="status" className={`text-sm break-words ${result?.ok === false ? 'text-destructive' : 'text-success'}`}>
        {result?.text}
      </p>
      {target && (
        <ConfirmModal
          title="Restore this snapshot?"
          confirmLabel="Restore"
          busyLabel="Restoring..."
          destructive={false}
          pending={restore.isPending}
          onCancel={() => setTarget(null)}
          onConfirm={() => restore.mutate(target.id)}
        >
          <p>
            Synced patterns go back to how they were on {formatDateTime(target.takenAt)}
            {' '}({plural(target.patternCount, 'pattern')}). Patterns the sync removed since then return and
            patterns it added since then are removed.
          </p>
          <p>
            Your own patterns, protected patterns, and your match counts and on/off choices are not changed.
            The next sync runs against the restored set.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}

export default CommunitySnapshotList;
