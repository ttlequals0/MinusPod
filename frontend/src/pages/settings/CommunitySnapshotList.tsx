import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import { btnBase, btnSecondary } from '../../components/buttonStyles';
import { labelBase, selectBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { getErrorMessage } from '../../api/client';
import {
  getCommunitySnapshots,
  getCommunitySyncSettings,
  restoreCommunitySnapshot,
  updateCommunitySyncSettings,
  type CommunitySnapshot,
} from '../../api/community';
import { formatDateTime, plural } from '../../utils/format';

function CommunitySnapshotList() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['communitySnapshots'], queryFn: getCommunitySnapshots });
  const { data: settings } = useQuery({ queryKey: ['communitySync'], queryFn: getCommunitySyncSettings });
  const keepId = useId();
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

  const setKeep = useMutation({
    mutationFn: (value: number) => updateCommunitySyncSettings({ communitySnapshotsKeep: value }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['communitySync'] });
      qc.invalidateQueries({ queryKey: ['communitySnapshots'] });
    },
  });
  const keep = setKeep.isPending ? setKeep.variables : (settings?.communitySnapshotsKeep ?? 3);

  const snapshots = data?.snapshots ?? [];

  return (
    <div className="pt-3 border-t border-border space-y-2">
      <h4 className={subHeading}>Sync history</h4>
      <p className="text-sm text-muted-foreground">
        Saved before each sync that changes patterns.
      </p>
      <div className="max-w-[11rem]">
        <label htmlFor={keepId} className={labelBase}>Copies to keep</label>
        <DemoDisabled>
          <select
            id={keepId}
            value={keep}
            disabled={setKeep.isPending}
            onChange={(e) => setKeep.mutate(Number(e.target.value))}
            className={`${selectBase} w-full`}
          >
            {[1, 2, 3].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </DemoDisabled>
      </div>
      {setKeep.isError && (
        <p className="text-sm text-destructive">{getErrorMessage(setKeep.error, 'Could not change this setting.')}</p>
      )}
      {snapshots.length === 0 && <p className="text-sm text-muted-foreground">No copies yet.</p>}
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
            Synced patterns go back to {formatDateTime(target.takenAt)} ({plural(target.patternCount, 'pattern')}).
            Your own and protected patterns are not changed.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}

export default CommunitySnapshotList;
