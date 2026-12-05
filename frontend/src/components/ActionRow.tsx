import type { ReactNode } from 'react';

// Tailwind reads class names as literals, so the rows are fixed pairs. The container is its own element
// because a container query cannot restyle the element that is the container.
const ROWS = {
  // One line at every width; the secondary sits left from 28rem and a lone child goes right.
  split: { container: '@container', row: 'flex items-center gap-2 @min-[28rem]:justify-between @min-[28rem]:[&>:only-child]:ml-auto' },
  // Right-aligned, wraps when the buttons do not fit.
  end: { container: '@container', row: 'flex flex-wrap items-center justify-end gap-2' },
  // Patterns page header: a container below sm only, since a container sizes to nothing in the header's row layout.
  header: { container: 'max-sm:@container', row: 'flex items-center gap-2 text-sm sm:gap-3 sm:justify-end' },
} as const;

// Controls that share a `split` row take equal space on narrow containers and their own width from 28rem.
export const ACTION_FILL = 'min-w-0 flex-1 justify-center @min-[28rem]:flex-none';
// Controls that share a `header` or `end` row take the space on phones and their own width from sm.
export const ACTION_GROW = 'min-w-0 flex-auto justify-center sm:flex-none';

export function ActionRow({ children, variant = 'split', className = '' }: {
  children: ReactNode; variant?: keyof typeof ROWS; className?: string;
}) {
  return (
    <div className={`${ROWS[variant].container} ${className}`.trim()}>
      <div className={ROWS[variant].row}>{children}</div>
    </div>
  );
}
