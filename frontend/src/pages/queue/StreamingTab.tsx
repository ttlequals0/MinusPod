import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { getStreamingStreams } from '../../api/streaming';
import type { StreamRun, StreamState } from '../../api/streaming';
import { Badge } from '../../components/Badge';
import { tint } from '../../components/badgeStyles';
import LoadingSpinner from '../../components/LoadingSpinner';
import QueryError from '../../components/QueryError';
import { pageDescription } from '../../components/pageStyles';
import { rowCard, tableBody, tableCard, tableHead, tableLink, tableRow, td, tdNum, th, thRight } from '../../components/tableStyles';
import { formatDateTime, formatElapsed, formatTimestamp, plural } from '../../utils/format';

type StateView = { label: string; tone: keyof typeof tint };

const STATE_VIEWS: Record<StreamState, StateView> = {
  fetching: { label: 'Starting', tone: 'warning' },
  streaming: { label: 'Streaming', tone: 'warning' },
  waiting: { label: 'Waiting for listener', tone: 'purple' },
  paused: { label: 'Stopped, queued', tone: 'purple' },
  done: { label: 'Finished, queued', tone: 'success' },
  error: { label: 'Failed', tone: 'destructive' },
  cancelled: { label: 'Cancelled', tone: 'neutral' },
  unknown: { label: 'Unknown', tone: 'neutral' },
};

const ACTIVE_STATES: ReadonlySet<string> = new Set(['fetching', 'streaming', 'waiting']);

function stateView(run: StreamRun): StateView {
  const base = STATE_VIEWS[run.state as StreamState] ?? STATE_VIEWS.unknown;
  if (run.followupQueued === false) {
    if (run.state === 'done') return { ...base, label: 'Finished' };
    if (run.state === 'paused') return { ...base, label: 'Stopped' };
  }
  return base;
}

function progressText(run: StreamRun): string {
  if (run.outputSeconds == null && run.duration == null) return '-';
  const done = formatTimestamp(run.outputSeconds ?? 0);
  return run.duration == null ? done : `${done} of ${formatTimestamp(run.duration)}`;
}

const adsTime = (run: StreamRun) => (run.adsSeconds == null || run.adsSeconds <= 0 ? '' : ` (${formatElapsed(run.adsSeconds)})`);

function adsText(run: StreamRun): string {
  return run.adsRemoved == null ? '-' : `${run.adsRemoved}${adsTime(run)}`;
}

function cardSummary(run: StreamRun): string {
  const progress = progressText(run);
  if (run.adsRemoved == null) return progress;
  const ads = `${plural(run.adsRemoved, 'ad')} removed${adsTime(run)}`;
  return progress === '-' ? ads : `${progress}, ${ads}`;
}

function StateCell({ run }: { run: StreamRun }) {
  const view = stateView(run);
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Badge tone={view.tone} wrap>{view.label}</Badge>
        {run.endedAt && (
          <span className="text-xs text-muted-foreground whitespace-nowrap">{formatDateTime(run.endedAt)}</span>
        )}
      </div>
      {run.error && <p className="mt-1 text-xs text-destructive break-words">{run.error}</p>}
    </>
  );
}

export default function StreamingTab() {
  const streams = useQuery({
    queryKey: ['streaming-streams'],
    queryFn: () => getStreamingStreams(),
    refetchInterval: (query) => {
      const hasActive = query.state.data?.streams.some((r) => ACTIVE_STATES.has(r.state));
      return hasActive ? 3000 : 15000;
    },
  });

  if (streams.isPending) return <LoadingSpinner size="sm" />;
  if (streams.isError) {
    return <QueryError title="Streams are unavailable." onRetry={() => void streams.refetch()} />;
  }

  const runs = streams.data.streams;
  if (runs.length === 0) {
    return (
      <div className={`${rowCard} space-y-1 text-center py-8`}>
        <p className="text-sm text-foreground">No streams yet.</p>
        <p className="text-sm text-muted-foreground">
          Play an unprocessed episode from its feed URL to start one.
        </p>
      </div>
    );
  }

  const episodeLink = (run: StreamRun) => (
    <Link to={`/feeds/${encodeURIComponent(run.slug)}/episodes/${encodeURIComponent(run.episodeId)}`} className={`${tableLink} break-words`}>
      {run.title}
    </Link>
  );
  const feedLink = (run: StreamRun) => (
    <Link to={`/feeds/${encodeURIComponent(run.slug)}`} className={`${tableLink} break-words`}>{run.feed}</Link>
  );

  return (
    <div className="space-y-3">
      <p className={pageDescription}>
        Episodes streaming while they process, newest activity first. A normal run follows unless turned off in Settings.
      </p>
      <div className={`hidden md:block ${tableCard}`}>
        <table className="w-full">
          <thead className={tableHead}>
            <tr>
              <th scope="col" className={th}>Episode</th>
              <th scope="col" className={th}>Feed</th>
              <th scope="col" className={th}>State</th>
              <th scope="col" className={thRight}>Progress</th>
              <th scope="col" className={thRight}>Ads removed</th>
            </tr>
          </thead>
          <tbody className={tableBody}>
            {runs.map((run) => (
              <tr key={`${run.slug}:${run.episodeId}`} className={tableRow}>
                <td className={td}>{episodeLink(run)}</td>
                <td className={td}>{feedLink(run)}</td>
                <td className={td}><StateCell run={run} /></td>
                <td className={`${tdNum} whitespace-nowrap`}>{progressText(run)}</td>
                <td className={`${tdNum} whitespace-nowrap`}>{adsText(run)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="space-y-3 md:hidden" data-testid="stream-cards">
        {runs.map((run) => (
          <div key={`${run.slug}:${run.episodeId}`} className={`${rowCard} space-y-2 text-sm`}>
            <div className="font-medium">{episodeLink(run)}</div>
            <div className="text-muted-foreground">{feedLink(run)}</div>
            <div><StateCell run={run} /></div>
            <p className="text-muted-foreground tabular-nums">
              {cardSummary(run)}
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}
