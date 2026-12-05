import type { ReactNode } from 'react';

// Shows `label` in a cell sized by the wider of `label` and `sizer`, so a button keeps one width as its label swaps.
export function SwapLabel({ label, sizer }: { label: ReactNode; sizer: ReactNode }) {
  return (
    <span className="inline-grid">
      <span className="col-start-1 row-start-1 text-center">{label}</span>
      <span aria-hidden="true" className="invisible col-start-1 row-start-1 select-none text-center">{sizer}</span>
    </span>
  );
}
