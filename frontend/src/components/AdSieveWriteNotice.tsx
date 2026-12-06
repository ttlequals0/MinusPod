import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { clearPatternHold, invalidateCommunitySync, retryCommunityHold } from '../api/community';
import type { CommunitySyncStatus } from '../api/community';
import { getErrorMessage } from '../api/client';
import { getSystemStatus } from '../api/settings';
import { serverSide } from '../utils/contractVersion';
import { formatDateTime } from '../utils/format';
import { btnBase, btnSecondary } from './buttonStyles';
import { DemoDisabled } from './DemoDisabled';

const PAUSE_ADVICE = { newer: ' Update MinusPod.', older: ' The server needs an update.', none: '' };

// Why votes and submissions are on hold: the server's API version differs from the one this MinusPod expects.
export function WritesPausedNotice({ paused }: { paused: NonNullable<CommunitySyncStatus['writesPaused']> }) {
  return (
    <p role="status" className="text-sm text-warning">
      Submitting and voting are paused: the AdSieve server uses API version {paused.server} and this
      MinusPod expects {paused.pinned}.{PAUSE_ADVICE[serverSide(paused.server, paused.pinned) ?? 'none']} Patterns still sync.
    </p>
  );
}

// Ends the AdSieve rate limit hold early; AdSieve's next 429 starts it again if it still limits this instance.
export function RetryHoldButton() {
  const qc = useQueryClient();
  const retry = useMutation({
    mutationFn: retryCommunityHold,
    // cleared false means no hold exists, so both outcomes drop it from the cache.
    onSuccess: () => {
      clearPatternHold(qc);
      invalidateCommunitySync(qc);
    },
  });
  return (
    <>
      <DemoDisabled>
        <button type="button" onClick={() => retry.mutate()} disabled={retry.isPending || retry.isSuccess}
          className={`${btnBase} ${btnSecondary} shrink-0 text-xs`}>
          Retry now
        </button>
      </DemoDisabled>
      {retry.isError && (
        <span role="alert" className="text-sm text-destructive">{getErrorMessage(retry.error, 'Could not retry now.')}</span>
      )}
    </>
  );
}

// A version pause blocks sending; an active rate limit only delays it, since sends wait in the queue until the limit resets.
export function useAdSieveWriteBlock(sync: Pick<CommunitySyncStatus, 'writesPaused'> | undefined) {
  const { data: system } = useQuery({ queryKey: ['status'], queryFn: () => getSystemStatus() });
  const holdUntil = system?.patternServer?.holdUntil ?? null;
  const rateLimited = !!holdUntil;
  const paused = sync?.writesPaused ?? null;
  const notice = (
    <>
      {paused && <WritesPausedNotice paused={paused} />}
      {rateLimited && (
        <div role="status" className="flex flex-wrap items-center gap-2 text-sm text-warning">
          <p>AdSieve is rate limiting this instance until {formatDateTime(holdUntil)}. Patterns sent now wait in the send queue until the limit resets.</p>
          <RetryHoldButton />
        </div>
      )}
    </>
  );
  return { blocked: !!paused, rateLimited, holdUntil, notice };
}
