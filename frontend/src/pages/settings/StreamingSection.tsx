import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { getStreamingStreams } from '../../api/streaming';
import type { StreamRun } from '../../api/streaming';
import LoadingSpinner from '../../components/LoadingSpinner';
import { pageDescription } from '../../components/pageStyles';
import { tableLink } from '../../components/tableStyles';

const stateTint = (run: StreamRun): string => {
  if (run.state === 'done') return 'text-green-500';
  if (run.state === 'error') return 'text-destructive';
  return 'text-amber-500';
};

export default function StreamingTab() {
  const streams = useQuery({
    queryKey: ['streaming-streams'],
    queryFn: getStreamingStreams,
    refetchInterval: 3000,
  });

  if (streams.isPending) return <LoadingSpinner size="sm" />;
  if (streams.isError) {
    return <p className="text-sm text-destructive">Could not load streaming runs. Refresh and try again.</p>;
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

  return (
    <div className="space-y-2">
      <p className={pageDescription}>
        Live previews: cut audio streams while the episode processes. The published episode follows through the
        normal pipeline.
      </p>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-muted-foreground">
            <th className="py-2 pr-4">Episode</th>
            <th className="py-2 pr-4">Feed</th>
            <th className="py-2 pr-4">State</th>
            <th className="py-2 pr-4">Progress</th>
            <th className="py-2">Ads removed</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={`${run.slug}:${run.episodeId}`} className="border-b border-border">
              <td className={`py-2 pr-4 ${tableLink}`}>
                <Link to={`/feeds/${encodeURIComponent(run.slug)}/episodes/${encodeURIComponent(run.episodeId)}`}>
                  {run.title}
                </Link>
              </td>
              <td className={`py-2 pr-4 ${tableLink}`}>
                <Link to={`/feeds/${encodeURIComponent(run.slug)}`}>{run.feed}</Link>
              </td>
              <td className={`py-2 pr-4 ${stateTint(run)}`}>
                {run.state}
                {run.error ? ` - ${run.error}` : ''}
              </td>
              <td className="py-2 pr-4">
                {run.duration
                  ? `${Math.round(run.outputSeconds ?? run.inputPos ?? 0)}s / ${Math.round(run.duration)}s`
                  : '-'}
              </td>
              <td className="py-2">
                {run.adsRemoved != null
                  ? `${run.adsRemoved} (${Math.round(run.adsSeconds ?? 0)}s)`
                  : '-'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
