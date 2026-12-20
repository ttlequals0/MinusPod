// Single-colour platform marks; the text beside them carries the meaning.
const common = { viewBox: '0 0 24 24', fill: 'currentColor', 'aria-hidden': true, focusable: false } as const;

export function AppleMark({ className }: { className?: string }) {
  return (
    <svg {...common} className={className}>
      <path d="M16.37 1.43c0 1.14-.46 2.22-1.2 3.01-.8.85-2.1 1.5-3.17 1.42-.14-1.1.4-2.25 1.15-3 .83-.85 2.2-1.47 3.22-1.43zM20.5 17.1c-.55 1.27-.82 1.84-1.52 2.96-.98 1.57-2.37 3.52-4.08 3.54-1.52.02-1.91-.99-3.97-.98-2.06.01-2.49 1-4.01.99-1.71-.02-3.02-1.78-4-3.35-2.74-4.36-3.03-9.47-1.34-12.2 1.2-1.94 3.1-3.07 4.88-3.07 1.81 0 2.95 1 4.45 1 1.45 0 2.33-1 4.43-1 1.58 0 3.26.86 4.46 2.35-3.92 2.15-3.28 7.75.7 8.76z" />
    </svg>
  );
}

export function AndroidMark({ className }: { className?: string }) {
  return (
    <svg {...common} className={className}>
      <path d="M17.6 9.48l1.84-3.18a.38.38 0 00-.66-.38l-1.86 3.22a11.5 11.5 0 00-9.84 0L5.22 5.92a.38.38 0 00-.66.38L6.4 9.48A10.78 10.78 0 001 18h22a10.78 10.78 0 00-5.4-8.52zM7 15.25a1.25 1.25 0 110-2.5 1.25 1.25 0 010 2.5zm10 0a1.25 1.25 0 110-2.5 1.25 1.25 0 010 2.5z" />
    </svg>
  );
}
