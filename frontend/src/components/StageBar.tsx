import { formatStageDetail } from '../utils/format';
import type { StageDetail } from '../api/status';

export function clampProgress(progress: number): number {
  return Math.max(0, Math.min(100, Number.isFinite(progress) ? progress : 0));
}

/** Thin tinted bar for the work done inside one stage; null without a usable total. */
export default function StageBar({ stageLabel, detail, className = '', hidden = false }: {
  stageLabel: string;
  detail: StageDetail | null | undefined;
  className?: string;
  // Inside a button the bar is not exposed, so the caller hides it from assistive tech.
  hidden?: boolean;
}) {
  const text = formatStageDetail(detail);
  if (!text || !detail) return null;
  const percent = clampProgress((detail.processed / detail.total) * 100);
  return (
    <div
      className={`h-1 bg-muted rounded-full overflow-hidden ${className}`}
      role="progressbar"
      aria-hidden={hidden || undefined}
      aria-label={`${stageLabel}: ${text.replace(' / ', ' of ')}`}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
    >
      <div className="h-full bg-primary/60 transition-[width] duration-300" style={{ width: `${percent}%` }} />
    </div>
  );
}
