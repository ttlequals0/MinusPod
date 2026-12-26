import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { getStreamingStreams } from '../../api/streaming';
import type { StreamRun } from '../../api/streaming';
import { Badge } from '../../components/Badge';
import { tint } from '../../components/badgeStyles';
import LoadingSpinner from '../../components/LoadingSpinner';
import QueryError from '../../components/QueryError';
import { pageDescription } from '../../components/pageStyles';
import { rowCard, tableBody, tableCard, tableHead, tableLink, tableRow, td, th } from '../../components/tableStyles';

type StateView = { label: string; tone: keyof typeof tint };

const STATE_VIEWS: Record<string, StateView> = {
  fetching: { label: 'Starting', tone: 'warning' },
  streaming: { label: 'Streaming', tone: 'warning' },
  waiting: { label: 'Waiting for listener', tone: 'purple' },
  paused: { label: 'Stopped, queued for processing', tone: 'purple' },
  done: { label: 'Finished, queued for processing', tone: 'success' },
  error: { label: 'Failed', tone: 'destructive' },
  cancelled: { label: 'Cancelled', tone: 'neutral' },
  unknown: { label: 'Unknown', tone: 'neutral' },
};

const stateView = (state: string): StateView => STATE_VIEWS[state] ?? STATE_VIEWS.unknown;

const seconds = (value: number) => `${Math.round(value)}s`;

function progressText(run: StreamRun): string {
  if (run.outputSeconds == null && run.duration == null) return '-';
  if (run.duration == null) return seconds(run.outputSeconds ?? 0);
  return `${seconds(run.outputSeconds ?? 0)} / ${seconds(run.duration)}`;
}

function adsText(run: StreamRun): string {
  if (run.adsRemoved == null) return '-';
  return run.adsSeconds == null ? `${run.adsRemoved}` : `${run.adsRemoved} (${seconds(run.adsSeconds)})`;
}

function StateCell({ run }: { run: StreamRun }) {
  const view = stateView(run.state);
  return (
    <>
      <Badge tone={view.tone} wrap>{view.label}</Badge>
      {run.error && <p className="mt-1 text-xs text-destructive break-words">{run.error}</p>}
    </>
  );
}

export default function StreamingTab() {
  const streams = useQuery({
    queryKey: ['streaming-streams'],
    queryFn: getStreamingStreams,
    refetchInterval: 3000,
  });

  if (streams.isPending) return <LoadingSpinner size="sm" />;
  if (streams.isError) {
    return <QueryError title="Streaming runs are unavailable." onRetry={() => void streams.refetch()} />;
  }

  const runs = streams.data.streams;
  if (runs.length === 0) {
    return (
      <div>
        <p className={pageDescription}>No streaming runs yet.</p>
        <p className="text-sm text-muted-foreground">
          Play an unprocessed episode from its feed URL to start one; it streams cut audio while it processes.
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
        Live previews: cut audio streams while the episode processes. The published episode follows through the
        normal pipeline.
      </p>
      <div className={`hidden md:block ${tableCard}`}>
        <table className="w-full">
          <thead className={tableHead}>
            <tr>
              <th scope="col" className={th}>Episode</th>
              <th scope="col" className={th}>Feed</th>
              <th scope="col" className={th}>State</th>
              <th scope="col" className={th}>Progress</th>
              <th scope="col" className={th}>Ads removed</th>
            </tr>
          </thead>
          <tbody className={tableBody}>
            {runs.map((run) => (
              <tr key={`${run.slug}:${run.episodeId}`} className={tableRow}>
                <td className={td}>{episodeLink(run)}</td>
                <td className={td}>{feedLink(run)}</td>
                <td className={td}><StateCell run={run} /></td>
                <td className={`${td} whitespace-nowrap tabular-nums`}>{progressText(run)}</td>
                <td className={`${td} whitespace-nowrap tabular-nums`}>{adsText(run)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="space-y-2 md:hidden" data-testid="stream-cards">
        {runs.map((run) => (
          <div key={`${run.slug}:${run.episodeId}`} className={`${rowCard} space-y-2 text-sm`}>
            <div className="font-medium">{episodeLink(run)}</div>
            <div className="text-muted-foreground">{feedLink(run)}</div>
            <div><StateCell run={run} /></div>
            <p className="text-muted-foreground tabular-nums">
              Progress {progressText(run)}; ads removed {adsText(run)}
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}
