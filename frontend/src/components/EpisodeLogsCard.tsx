import { useState } from 'react';
import RunLogViewer from './RunLogViewer';
import { formatDateTime } from '../utils/format';
import type { EpisodeProcessingRun } from '../api/types';
import { btnBase, btnOutline } from './buttonStyles';

interface EpisodeLogsCardProps {
  slug: string;
  episodeId: string;
  runs: EpisodeProcessingRun[];
}

function EpisodeLogsCard({ slug, episodeId, runs }: EpisodeLogsCardProps) {
  const [openRun, setOpenRun] = useState<{ runNumber: number; historyId?: number } | null>(null);
  const anyStored = runs.some((run) => run.hasLog);

  return (
    <div>
      {!anyStored && (
        <p className="text-sm text-muted-foreground mb-3">
          No stored logs. Enable log storage in Settings or this feed&apos;s settings.
        </p>
      )}

      <ul className="text-sm">
        {runs.map((run) => (
          <li
            key={run.historyId ?? `${run.runNumber}-${run.processedAt}`}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2 border-b border-border/50 last:border-b-0"
          >
            <span className="font-medium">Run {run.runNumber}</span>
            <span className="text-muted-foreground">{formatDateTime(run.processedAt)}</span>
            <span className="text-muted-foreground">
              {run.stats?.mode === 'chapters' ? 'Chapter regeneration' : 'Audio processing'}
            </span>
            {run.status === 'failed' && <span className="text-destructive">failed</span>}
            <span className="ml-auto">
              {run.hasLog ? (
                <button
                  type="button"
                  onClick={() => setOpenRun({ runNumber: run.runNumber, historyId: run.historyId })}
                  aria-label={`View log for run ${run.runNumber}`}
                  className={`${btnBase} ${btnOutline}`}
                >
                  View log
                </button>
              ) : (
                <span className="text-muted-foreground">Not stored</span>
              )}
            </span>
          </li>
        ))}
      </ul>

      {openRun !== null && (
        <RunLogViewer
          slug={slug}
          episodeId={episodeId}
          runNumber={openRun.runNumber}
          historyId={openRun.historyId}
          onClose={() => setOpenRun(null)}
        />
      )}
    </div>
  );
}

export default EpisodeLogsCard;
