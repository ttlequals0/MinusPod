import { useId, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Modal } from './Modal';
import QueryError from './QueryError';
import { SkeletonRows } from './Skeleton';
import { episodeRunLogDownloadUrl, getEpisodeRunLog } from '../api/feeds';
import { getErrorMessage } from '../api/client';
import type { RunLogLine } from '../api/types';
import { usePagedList } from '../hooks/usePagedList';
import { btnBase, btnPrimary, btnOutline, touchTarget } from './buttonStyles';
import { inputBase } from './fieldStyles';
import { cardTitle } from './pageStyles';
import { IS_DEMO } from '../demo/flag';
import { DemoExplainer } from './DemoExplainer';

interface RunLogViewerProps {
  slug: string;
  episodeId: string;
  runNumber: number;
  historyId?: number;
  onClose: () => void;
}

const LEVELS = ['debug', 'info', 'warning', 'error'] as const;
type Level = typeof LEVELS[number];

// Chip each known level answers to; critical rides the error chip. A level
// missing here (custom handlers) matches no chip and is never hidden.
const LEVEL_CHIP: Record<string, Level> = {
  debug: 'debug', info: 'info', warning: 'warning', error: 'error', critical: 'error',
};
const LEVEL_LABEL: Record<Level, string> = {
  debug: 'Debug', info: 'Info', warning: 'Warning', error: 'Error',
};
// The left rail carries severity so the eye can scan the gutter, not the text.
const LEVEL_STYLE: Record<string, { rail: string; tag: string }> = {
  debug: { rail: 'border-l-border', tag: 'text-muted-foreground' },
  info: { rail: 'border-l-border', tag: 'text-foreground' },
  warning: { rail: 'border-l-warning', tag: 'text-warning' },
  error: { rail: 'border-l-destructive', tag: 'text-destructive' },
  critical: { rail: 'border-l-destructive', tag: 'text-destructive' },
};

function clockTime(ts: string): string {
  const at = new Date(ts);
  return Number.isNaN(at.getTime()) ? ts : at.toISOString().slice(11, 19);
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function RunLogViewer({ slug, episodeId, runNumber, historyId, onClose }: RunLogViewerProps) {
  const titleId = useId();
  // No chips selected means no level filter; selecting chips keeps only
  // those levels. Matches how the pills read at a glance.
  const [selectedLevels, setSelectedLevels] = useState<ReadonlySet<Level>>(new Set());
  const [search, setSearch] = useState('');

  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['runLog', slug, episodeId, runNumber, historyId ?? null],
    queryFn: () => getEpisodeRunLog(slug, episodeId, runNumber, historyId),
    enabled: !IS_DEMO,
  });

  const lines: RunLogLine[] = useMemo(() => data?.lines ?? [], [data]);
  // Filtered here rather than through the endpoint's own level param, so
  // switching chips costs nothing; the server filter serves API callers.
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return lines.filter((line) => {
      if (selectedLevels.size > 0) {
        const chip = LEVEL_CHIP[line.level?.toLowerCase()];
        if (chip !== undefined && !selectedLevels.has(chip)) return false;
      }
      return !needle || line.msg.toLowerCase().includes(needle);
    });
  }, [lines, selectedLevels, search]);

  const { shown, reset, onScroll } = usePagedList(filtered.length);
  const visible = filtered.slice(0, shown);

  const onFilterChange = (apply: () => void) => {
    apply();
    reset();
  };

  if (IS_DEMO) {
    return (
      <Modal
        ariaLabelledBy={titleId} onClose={onClose} panelClassName="w-full max-w-lg flex flex-col text-foreground"
        header={(
          <h2 id={titleId} className={cardTitle}>Run {runNumber} log</h2>
        )}
      >
        <div className="p-4">
          <DemoExplainer title="Run logs">Run logs are not part of the demo snapshot.</DemoExplainer>
        </div>
      </Modal>
    );
  }

  return (
    <Modal
      ariaLabelledBy={titleId} onClose={onClose} panelClassName="w-full max-w-5xl h-[90dvh] flex flex-col text-foreground"
      header={(
        <div className="min-w-0">
          <h2 id={titleId} className={cardTitle}>Run {runNumber} log</h2>
          <p className="text-sm text-muted-foreground">
            {data ? `${lines.length} lines, ${formatBytes(data.bytes)}` : 'Pipeline log for this run'}
          </p>
        </div>
      )}
      footer={(
        <div className="flex flex-wrap items-center justify-between gap-2 w-full text-sm text-muted-foreground">
          <span>{filtered.length} of {lines.length} lines</span>
          {data?.truncated && (
            <span className="text-warning">This run hit the 20 MB cap, so the rest of the log is missing.</span>
          )}
        </div>
      )}
    >
      <div className="h-full overflow-y-auto p-4 space-y-3" onScroll={onScroll}>
        <div className="flex flex-wrap items-center gap-3 pb-3 border-b border-border">
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter by level">
            {LEVELS.map((level) => (
              <button
                key={level}
                type="button"
                aria-pressed={selectedLevels.has(level)}
                onClick={() => onFilterChange(() => setSelectedLevels((prev) => {
                  const next = new Set(prev);
                  if (next.has(level)) next.delete(level); else next.add(level);
                  return next;
                }))}
                className={`${btnBase} ${selectedLevels.has(level) ? btnPrimary : btnOutline}`}
              >
                {LEVEL_LABEL[level]}
              </button>
            ))}
          </div>
          <input
            type="search"
            aria-label="Search this log"
            placeholder="Search lines"
            value={search}
            onChange={(e) => onFilterChange(() => setSearch(e.target.value))}
            className={`${inputBase} flex-1 min-w-40`}
          />
          <a
            href={episodeRunLogDownloadUrl(slug, episodeId, runNumber, historyId)}
            download
            className={`${btnBase} ${btnOutline} ${touchTarget}`}
          >
            Download
          </a>
        </div>
        {isLoading && <SkeletonRows count={6} />}
        {error && (
          <QueryError title={getErrorMessage(error, 'Could not load the run log.')} onRetry={() => void refetch()} retrying={isFetching} />
        )}
        {!isLoading && !error && filtered.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {lines.length === 0 ? 'No log lines yet.' : 'No lines match these filters.'}
          </p>
        )}
        {visible.length > 0 && (
          <p className="mb-1 text-xs text-muted-foreground">Times are UTC.</p>
        )}
        {visible.length > 0 && (
          <ol className="font-mono text-xs space-y-px">
            {visible.map((line, i) => {
              const style = LEVEL_STYLE[line.level?.toLowerCase()] ?? LEVEL_STYLE.info;
              return (
                <li
                  key={`${line.ts}-${i}`}
                  className={`flex flex-col gap-0.5 border-l-2 pl-3 py-1 sm:flex-row sm:gap-3 sm:py-0.5 ${style.rail}`}
                >
                  {/* Narrow screens stack the stamp above its line; sm: drops
                      this wrapper so time and level align as columns again. */}
                  <div className="flex items-baseline gap-3 sm:contents">
                    <span className="text-muted-foreground shrink-0" title={line.ts}>
                      {clockTime(line.ts)}
                    </span>
                    <span className={`shrink-0 uppercase sm:w-16 ${style.tag}`}>{line.level}</span>
                  </div>
                  {/* min-w-0 lets a long URL wrap instead of widening the row. */}
                  <span className="min-w-0 whitespace-pre-wrap break-words">{line.msg}</span>
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </Modal>
  );
}

export default RunLogViewer;
