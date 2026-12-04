import { useQuery } from '@tanstack/react-query';
import type { CommunitySyncStatus } from '../api/community';
import { getSystemStatus } from '../api/settings';
import { serverSide } from '../utils/contractVersion';
import { formatDateTime } from '../utils/format';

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

// A version pause or an active AdSieve rate limit; `blocked` is true while either holds sending back.
export function useAdSieveWriteBlock(sync: Pick<CommunitySyncStatus, 'writesPaused'> | undefined) {
  const { data: system } = useQuery({ queryKey: ['status'], queryFn: () => getSystemStatus() });
  const holdUntil = system?.patternServer?.holdUntil ?? null;
  const rateLimited = !!holdUntil;
  const paused = sync?.writesPaused ?? null;
  const notice = (
    <>
      {paused && <WritesPausedNotice paused={paused} />}
      {rateLimited && (
        <p role="status" className="text-sm text-warning">
          AdSieve is rate limiting this instance until {formatDateTime(holdUntil)}. Patterns are sent after that.
        </p>
      )}
    </>
  );
  return { blocked: !!paused || rateLimited, notice };
}
