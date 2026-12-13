import { useId, useState } from 'react';
import { Eye, EyeOff } from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import CopyButton from '../../components/CopyButton';
import { DemoDisabled } from '../../components/DemoDisabled';
import { getErrorMessage } from '../../api/client';
import {
  getCommunityInstanceId, invalidateCommunitySync, updateCommunitySyncSettings, type CommunitySyncSettings,
} from '../../api/community';
import { btnBase, btnSecondary, touchTarget } from '../../components/buttonStyles';
import { inputBase, labelBase } from '../../components/fieldStyles';
import { subCard, subHeading } from '../../components/pageStyles';
import SavedBadge from './SavedBadge';

const ID_PATTERN = /^[0-9a-fA-F]{64}$/;

// The private ID lives only in component state: it is revealed on demand and never enters the query cache.
function AdSieveIdentity({ settings }: { settings: CommunitySyncSettings }) {
  const qc = useQueryClient();
  const pasteId = useId();
  const [shown, setShown] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState<string | null>(null);

  const reveal = useMutation({
    mutationFn: getCommunityInstanceId,
    onSuccess: (r) => { setShown(r.instanceId); setError(null); },
    onError: (e: unknown) => setError(getErrorMessage(e, 'Could not show the instance ID.')),
  });
  const save = useMutation({
    mutationFn: (instanceId: string) => updateCommunitySyncSettings({ instanceId }),
    onSuccess: () => {
      setDraft('');
      setShown(null);
      setError(null);
      invalidateCommunitySync(qc);
    },
    onError: (e: unknown) => setError(getErrorMessage(e, 'Could not save the instance ID.')),
  });

  const trimmed = draft.trim();
  const valid = ID_PATTERN.test(trimmed);
  const revealed = shown !== null;

  return (
    <div className="pt-3 border-t border-border space-y-3">
      <h4 className={subHeading}>Instance ID</h4>
      <p className="text-sm text-muted-foreground">
        This random ID identifies your votes and submissions. AdSieve receives it and stores only its hash, shown below.
      </p>
      {settings.publicSubmitterId && (
        <div>
          <span className={labelBase}>Public ID</span>
          <div className={`${subCard} p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2`}>
            <code className="min-w-0 flex-1 break-all font-mono text-xs text-foreground" data-testid="public-submitter-id">
              {settings.publicSubmitterId}
            </code>
            <CopyButton
              text={settings.publicSubmitterId}
              label="Copy public ID"
              variant="secondary"
              className={`${touchTarget} px-3 py-1.5 text-sm shrink-0 max-sm:w-full justify-center`}
              labelClassName="text-sm"
            />
          </div>
        </div>
      )}
      {settings.instanceIdSet && (
        <div className="space-y-1">
          <span className={labelBase}>Private instance ID</span>
          <div className="flex flex-wrap items-center gap-2">
            <code
              data-testid="instance-id-value"
              className={`${inputBase} min-w-0 flex-1 basis-full sm:basis-64 max-w-md break-all font-mono h-auto ${revealed ? 'select-all' : 'tracking-widest'}`}
            >
              {shown ?? '\u2022'.repeat(24)}
            </code>
            <button
              type="button"
              className={`${btnBase} ${btnSecondary} ${touchTarget} min-w-0 flex-1 justify-center sm:flex-none`}
              aria-pressed={revealed}
              disabled={reveal.isPending}
              onClick={() => (revealed ? setShown(null) : reveal.mutate())}
            >
              {revealed ? <EyeOff className="w-4 h-4" aria-hidden="true" /> : <Eye className="w-4 h-4" aria-hidden="true" />}
              {revealed ? 'Hide' : 'Show'}
            </button>
            {revealed && (
              <CopyButton text={shown} label="Copy" variant="secondary" className={`${touchTarget} px-3 py-1.5 text-sm min-w-0 flex-1 justify-center sm:flex-none`} labelClassName="text-sm" />
            )}
          </div>
          <p className="text-sm text-muted-foreground">
            Keep it private. Anyone with it can vote and submit as you. Copy it to use the same identity on another instance.
          </p>
        </div>
      )}
      <div className="space-y-2">
        <label htmlFor={pasteId} className={labelBase}>Use an existing ID</label>
        <div className="flex items-center gap-2">
          <input
            id={pasteId}
            type="password"
            autoComplete="off"
            className={`${inputBase} min-w-0 flex-1 max-w-md font-mono`}
            placeholder="64 hex digits"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            aria-invalid={trimmed !== '' && !valid ? true : undefined}
          />
          <DemoDisabled>
            <button
              type="button"
              className={`${btnBase} ${btnSecondary} shrink-0`}
              disabled={!valid || save.isPending}
              onClick={() => save.mutate(trimmed)}
            >
              {save.isPending ? 'Saving...' : 'Use this ID'}
            </button>
          </DemoDisabled>
        </div>
        {save.isSuccess && !error && <SavedBadge />}
        <p className="text-sm text-muted-foreground">This replaces the current ID, and the old one cannot be recovered unless you copied it first. There is no button to make a new random ID.</p>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </div>
  );
}

export default AdSieveIdentity;
