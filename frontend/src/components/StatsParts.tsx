import type { ReactNode } from 'react';
import { subCard, subHeading, summaryValue } from './pageStyles';

export interface BreakdownItem { key: string; label: string; value: number; text: string }

const TONE = {
  default: '',
  primary: 'text-primary',
  success: 'text-success',
  warning: 'text-warning',
  destructive: 'text-destructive',
} as const;

export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-3">
      <h3 className={subHeading}>{title}</h3>
      {children}
    </div>
  );
}

export const COMPACT_GRID_3 = 'grid grid-cols-2 min-[460px]:grid-cols-3 gap-x-4 gap-y-3';

export function SubPanel({
  title,
  as = 'h3',
  className,
  children,
}: {
  title: string;
  as?: 'h3' | 'h4';
  className?: string;
  children: ReactNode;
}) {
  const Heading = as;
  return (
    <div className={`${subCard} p-4 space-y-3 ${className ?? ''}`}>
      <Heading className={subHeading}>{title}</Heading>
      {children}
    </div>
  );
}

// Preserves row-span-3 subgrid baseline alignment for metrics nested inside a SubPanel.
export function CompactMetric({
  label,
  value,
  hint,
  tone = 'default',
  className,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: keyof typeof TONE;
  className?: string;
}) {
  return (
    <div className={`row-span-3 grid min-w-0 grid-rows-subgrid justify-items-start gap-y-0 text-left ${className ?? ''}`}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`${summaryValue} ${TONE[tone]}`}>{value}</div>
      {hint != null && <div className="text-xs text-muted-foreground">{hint}</div>}
    </div>
  );
}

// Bars scale to the largest row; the count is also text so touch users never rely on the bar.
export function BreakdownList({ label, items }: { label: string; items: BreakdownItem[] }) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return (
    <ul aria-label={label} className="space-y-2">
      {items.map((item) => (
        <li key={item.key}>
          <div className="flex items-baseline justify-between gap-2 text-sm">
            <span className="min-w-0 break-words text-foreground">{item.label}</span>
            <span className="shrink-0 tabular-nums text-muted-foreground">{item.text}</span>
          </div>
          <div aria-hidden="true" className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted">
            <div className="h-full rounded-full bg-primary" style={{ width: `${(item.value / max) * 100}%` }} />
          </div>
        </li>
      ))}
    </ul>
  );
}
