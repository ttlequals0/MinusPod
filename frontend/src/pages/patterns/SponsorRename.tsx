import { ArrowRight } from 'lucide-react';
import { badgeBase, tint } from '../../components/badgeStyles';

export function SponsorRename({ from, to, combined = false }: { from: string; to: string; combined?: boolean }) {
  return (
    <div className="space-y-1">
      {combined && <span className={`${badgeBase} ${tint.blue}`}>Trim and rename</span>}
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-muted-foreground line-through">{from}</span>
        <ArrowRight className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
        <span className="sr-only">to</span>
        <span className="font-medium text-foreground">{to}</span>
      </p>
    </div>
  );
}
