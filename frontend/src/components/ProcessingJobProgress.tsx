import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { getStageLabel } from '../utils/processingStage';
import { focusRing } from './fieldStyles';
import { formatElapsed, formatStageDetail } from '../utils/format';
import type { StageDetail } from '../api/status';
import StageBar, { clampProgress } from './StageBar';
import { Badge } from './Badge';

interface ProcessingJobProgressData {
  slug: string;
  episodeId: string;
  title: string;
  podcastName: string;
  stage: string;
  progress: number;
  stageDetail?: StageDetail | null;
  lane?: string;
}

export default function ProcessingJobProgress({
  job,
  elapsed,
  linkTo,
  actions,
  className = '',
  testId,
  compact = false,
}: {
  job: ProcessingJobProgressData;
  elapsed: number;
  linkTo?: string;
  actions?: ReactNode;
  className?: string;
  testId?: string;
  compact?: boolean;
}) {
  const stageLabel = getStageLabel(job.stage);
  const progress = clampProgress(job.progress);
  const detailText = formatStageDetail(job.stageDetail);
  const title = linkTo ? (
    <Link to={linkTo} className={`block font-medium text-primary hover:underline sm:truncate ${compact ? 'text-sm' : ''} ${focusRing}`}>
      {job.title}
    </Link>
  ) : (
    <p className={`${compact ? 'text-sm' : ''} font-medium text-foreground sm:truncate`}>{job.title}</p>
  );

  return (
    <div className={className} data-testid={testId}>
      <div className="flex items-start justify-between gap-3 max-sm:flex-col max-sm:items-stretch max-sm:gap-1">
        <div className="min-w-0 flex-1">
          {title}
          <div className="flex items-center gap-2 min-w-0">
            <p className={`${compact ? 'text-xs' : 'text-sm'} text-muted-foreground truncate`}>{job.podcastName}</p>
            {job.lane === 'stream' && <Badge tone="secondary" className="shrink-0">Stream</Badge>}
          </div>
        </div>
        <div className="sm:shrink-0 sm:text-right">
          <p className="text-sm font-medium text-primary">{stageLabel}</p>
          <p className="text-xs text-muted-foreground tabular-nums">
            {detailText && `${detailText} - `}{Math.round(progress)}% - {formatElapsed(elapsed)}
          </p>
        </div>
      </div>
      <div
        className={`${compact ? 'mt-2' : 'mt-3'} h-2 bg-muted rounded-full overflow-hidden`}
        role="progressbar"
        aria-label={`${stageLabel} progress`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
      >
        <div className="h-full bg-primary transition-[width] duration-300" style={{ width: `${progress}%` }} />
      </div>
      <StageBar stageLabel={stageLabel} detail={job.stageDetail} className="mt-1.5" />
      {actions && <div className="mt-3 flex justify-end">{actions}</div>}
    </div>
  );
}
