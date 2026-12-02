import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import { getErrorMessage } from '../../api/client';
import ToggleSwitch from '../../components/ToggleSwitch';
import {
  getCommunitySyncSettings,
  updateCommunitySyncSettings,
  purgeAllCommunityPatterns,
} from '../../api/community';
import CommunitySnapshotList from './CommunitySnapshotList';
import { btnBase, btnSecondary, btnDestructive, btnDestructiveOutline } from '../../components/buttonStyles';
import { subHeading } from '../../components/pageStyles';
import { underToggle } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';

function CommunityPatternsSection() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ['communitySync'],
    queryFn: getCommunitySyncSettings,
  });

  const [confirmPurge, setConfirmPurge] = useState(false);
  const [purgeResult, setPurgeResult] = useState<string | null>(null);

  const setMatching = useMutation({
    mutationFn: (value: boolean) => updateCommunitySyncSettings({ communityPatternsMatchingEnabled: value }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['communitySync'] });
      qc.invalidateQueries({ queryKey: ['communitySyncStatus'] });
    },
  });
  const matching = setMatching.isPending ? setMatching.variables : (data?.communityPatternsMatchingEnabled ?? true);

  const purge = useMutation({
    mutationFn: purgeAllCommunityPatterns,
    onSuccess: (res) => {
      setPurgeResult(`Removed ${res.deleted} community pattern${res.deleted === 1 ? '' : 's'}.`);
      setConfirmPurge(false);
      qc.invalidateQueries({ queryKey: ['patterns'] });
      qc.invalidateQueries({ queryKey: ['patternStats'] });
      qc.invalidateQueries({ queryKey: ['communitySync'] });
    },
    onError: (e: unknown) =>
      setPurgeResult(e instanceof Error ? `Could not remove patterns: ${e.message}` : 'Could not remove patterns.'),
  });

  return (
    <CollapsibleSection title="Community patterns">
      {isLoading ? (
        <SkeletonRows count={3} />
      ) : (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Syncing from the community pattern set has ended. AdSieve sync comes in a later release.
            Patterns already here keep working.
          </p>

          <div className="pt-2 border-t border-border space-y-2">
            <label className="flex items-center gap-3 cursor-pointer">
              <DemoDisabled>
                <ToggleSwitch
                  checked={matching}
                  onChange={(v) => setMatching.mutate(v)}
                  disabled={setMatching.isPending}
                  ariaLabel="Use community patterns to find ads"
                />
              </DemoDisabled>
              <span className="text-sm font-medium text-foreground">Use community patterns to find ads</span>
            </label>
            <p className={`text-sm text-muted-foreground ${underToggle}`}>
              When off, synced patterns stay and keep syncing but are not matched. Applies from the next episode.
            </p>
            {setMatching.isError && (
              <p className="text-sm text-destructive">{getErrorMessage(setMatching.error, 'Could not change this setting.')}</p>
            )}
          </div>

          <CommunitySnapshotList />

          <div className="pt-3 border-t border-border space-y-2">
            <h4 className={subHeading}>Remove all community patterns</h4>
            <p className="text-sm text-muted-foreground">
              Wipes every pattern with source=community from this instance, including any
              you marked Protect from sync. Local and imported patterns are left alone.
              Sync history is removed too.
            </p>
            {confirmPurge ? (
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => purge.mutate()}
                  disabled={purge.isPending}
                  className={`${btnBase} ${btnDestructive}`}
                >
                  {purge.isPending ? 'Removing...' : 'Remove all patterns'}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmPurge(false)}
                  disabled={purge.isPending}
                  className={`${btnBase} ${btnSecondary}`}
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => { setPurgeResult(null); setConfirmPurge(true); }}
                className={`${btnBase} ${btnDestructiveOutline}`}
              >
                Remove all community patterns
              </button>
            )}
            {purgeResult && (
              <p className={`text-sm ${purgeResult.startsWith('Could not remove patterns') ? 'text-destructive' : 'text-success'}`}>
                {purgeResult}
              </p>
            )}
          </div>
        </div>
      )}
    </CollapsibleSection>
  );
}

export default CommunityPatternsSection;
