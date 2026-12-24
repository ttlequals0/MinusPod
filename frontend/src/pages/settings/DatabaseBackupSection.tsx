import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { formatDateTime } from '../../utils/format';
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import { getErrorMessage } from '../../api/client';
import ToggleSwitch from '../../components/ToggleSwitch';
import {
  getDatabaseBackupSettings,
  updateDatabaseBackupSettings,
  runDatabaseBackupNow,
} from '../../api/settings';
import { formatStorage } from './settingsUtils';
import SavedBadge from './SavedBadge';
import CronScheduleField from './CronScheduleField';
import NumberInput from '../../components/NumberInput';
import { btnBase, btnLg, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { inputBase } from '../../components/fieldStyles';
import { IS_DEMO } from '../../demo/flag';
import { DemoExplainer } from '../../components/DemoExplainer';
import { useIsMacApp } from '../../hooks/useIsMacApp';

interface Draft {
  enabled?: boolean;
  cron?: string;
  dest?: string;
  keepCount?: number;
}

function DatabaseBackupSection() {
  const isMacApp = useIsMacApp();
  const qc = useQueryClient();
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['dbBackup'],
    queryFn: getDatabaseBackupSettings,
  });

  const [draft, setDraft] = useState<Draft>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const enabled = draft.enabled ?? data?.enabled ?? false;
  const cron = draft.cron ?? data?.cron ?? '30 3 * * *';
  const dest = draft.dest ?? data?.dest ?? '';
  const keepCount = draft.keepCount ?? data?.keepCount ?? 1;
  useUnsavedChanges(!!data && (enabled !== data.enabled || cron !== data.cron
    || dest !== data.dest || keepCount !== data.keepCount));

  const save = useMutation({
    mutationFn: () => updateDatabaseBackupSettings({ enabled, cron, dest, keepCount }),
    onSuccess: () => {
      setSaveError(null);
      setDraft({});
      qc.invalidateQueries({ queryKey: ['dbBackup'] });
    },
    onError: (e: unknown) => setSaveError(getErrorMessage(e, 'Could not save settings.')),
  });

  const runNow = useMutation({
    mutationFn: runDatabaseBackupNow,
    // Invalidate on success AND error so a failed manual run refetches the
    // status block and shows lastError (the 500 body is a flat message only).
    onSettled: () => qc.invalidateQueries({ queryKey: ['dbBackup'] }),
  });

  // React Compiler memoizes this automatically; a manual useMemo would trip the
  // preserve-memoization rule because the inferred dep is `data`, broader than
  // `data?.lastSummary`.
  const lastSummary = (() => {
    if (!data?.lastSummary) return null;
    try {
      return JSON.parse(data.lastSummary) as {
        path: string;
        sizeBytes: number;
        durationMs: number;
      };
    } catch {
      return null;
    }
  })();

  return (
    <CollapsibleSection
      title="Scheduled backups"
      storageKey="settings-section-scheduled-backups"
    >
      {IS_DEMO ? (
        <DemoExplainer title="Database backup">Backups need a running instance.</DemoExplainer>
      ) : isLoading ? (
        <SkeletonRows count={2} />
      ) : isError || !data ? (
        // A failed GET must not render the editable form from fallback defaults;
        // one Save click would overwrite the real stored settings.
        <div className="space-y-2">
          <p className="text-sm text-destructive">
            Could not load backup settings.
          </p>
          <button
            type="button"
            onClick={() => refetch()}
            className={`${btnBase} ${btnSecondary}`}
          >
            Retry
          </button>
        </div>
      ) : (
        <div className="space-y-4">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={enabled}
              onChange={(v) => setDraft((d) => ({ ...d, enabled: v }))}
              ariaLabel={enabled ? 'Scheduled backups enabled' : 'Scheduled backups disabled'}
            />
            <span className="text-sm font-medium text-foreground">
              Enable scheduled backups
            </span>
          </label>
          <p className="text-sm text-muted-foreground -mt-2">
            Backups are unencrypted. Choose a trusted destination. Back up now works with scheduling off.
          </p>

          {enabled && (
            <CronScheduleField
              id="db-backup-cron"
              value={cron}
              onChange={(v) => setDraft((d) => ({ ...d, cron: v }))}
              placeholder="30 3 * * *"
            />
          )}

          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-3">
              <label
                htmlFor="db-backup-dest"
                className="text-sm text-muted-foreground whitespace-nowrap"
              >
                Destination
              </label>
              <input
                id="db-backup-dest"
                aria-describedby="db-backup-dest-help"
                type="text"
                value={dest}
                onChange={(e) => setDraft((d) => ({ ...d, dest: e.target.value }))}
                placeholder={data?.effectiveDest}
                className={`${inputBase} flex-1 min-w-0 font-mono`}
              />
            </div>
            <p id="db-backup-dest-help" className="text-xs text-muted-foreground">
              {isMacApp
                ? 'Folder path on this Mac. Leave blank to use the default.'
                : 'Directory path on the server. Empty uses the default.'}
            </p>
            {data.destError && (
              <p role="alert" className="text-xs text-warning">
                The stored destination is refused: {data.destError}. Backups will fail until it is changed.
              </p>
            )}
            {data.destWritable === false && !data.destError && (
              // Render whenever the stored dest is not writable, including the
              // case where validation failed and effectiveDest came back empty;
              // fall back to the entered path so the message still names it.
              <p className="text-xs text-warning">
                {data.effectiveDest || dest || 'The backup destination'} is not
                writable. Backups will fail until this is fixed.
              </p>
            )}
          </div>

          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-3">
              <label
                htmlFor="db-backup-keep"
                className="text-sm text-muted-foreground whitespace-nowrap"
              >
                Copies to keep
              </label>
              <NumberInput
                id="db-backup-keep"
                ariaDescribedBy="db-backup-keep-help"
                min={1}
                max={365}
                step={1}
                fallback={1}
                value={keepCount}
                onCommit={(n) => {
                  setDraft((d) => ({
                    ...d,
                    keepCount: n,
                  }));
                }}
                className="w-20"
              />
            </div>
            <p id="db-backup-keep-help" className="text-xs text-muted-foreground">
              1 overwrites a single file; higher keeps timestamped copies and
              prunes the oldest.
            </p>
          </div>

          {saveError && (
            <p className="text-sm text-destructive">{saveError}</p>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => save.mutate()}
              disabled={save.isPending}
              className={`${btnLg} ${btnPrimary}`}
            >
              {save.isPending ? 'Saving...' : 'Save'}
            </button>
            <button
              type="button"
              onClick={() => runNow.mutate()}
              disabled={runNow.isPending}
              className={`${btnLg} ${btnSecondary}`}
            >
              {runNow.isPending ? 'Backing up...' : 'Back up now'}
            </button>
            {save.isSuccess && <SavedBadge className="ml-1" />}
            {runNow.isSuccess && (
              <span className="ml-1 text-sm text-success">
                Backup complete
              </span>
            )}
            {runNow.isError && (
              <span className="ml-1 text-sm text-destructive">
                {(runNow.error as Error)?.message || 'Could not run backup.'}
              </span>
            )}
          </div>

          <div className="text-sm text-muted-foreground pt-2 border-t border-border">
            <div>
              <span className="font-medium text-foreground">Last backup:</span>{' '}
              {formatDateTime(data?.lastRun ?? null)}
            </div>
            {lastSummary && (
              <div>
                <span className="font-medium text-foreground">Last result:</span>{' '}
                {lastSummary.path} ({formatStorage(lastSummary.sizeBytes / (1024 * 1024))},{' '}
                {(lastSummary.durationMs / 1000).toFixed(1)}s)
              </div>
            )}
            {data?.lastError && (
              <div className="text-destructive">
                <span className="font-medium">Last error:</span> {data.lastError}
              </div>
            )}
          </div>
        </div>
      )}
    </CollapsibleSection>
  );
}

export default DatabaseBackupSection;
