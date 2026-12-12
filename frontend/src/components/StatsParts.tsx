import type { ReactNode } from 'react';
import { subHeading } from './pageStyles';

export interface BreakdownItem { key: string; label: string; value: number; text: string }

export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-3">
      <h3 className={subHeading}>{title}</h3>
      {children}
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
          <div className="flex items-baseline justify-between gap-3 text-sm">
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
