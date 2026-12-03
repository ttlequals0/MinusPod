import { useState } from 'react';
import type { AdPattern } from '../api/patterns';
import { isAdSievePattern } from '../api/patterns';
import { Badge } from './Badge';
import { ScopeBadge } from './ScopeBadge';
import { SegmentCategoryBadge } from './SegmentCategoryBadge';
import { adSieveStateItems, type StateItem, type StateKey } from './AdSieveStateBadges';
import { btnOutline } from './buttonStyles';
import { tableActionBtn } from './rowActionStyles';

// First match wins when the cell shows one state badge; the rest sit behind the +N control.
export const STATE_PRIORITY: StateKey[] = ['removed', 'rejected', 'not_used', 'edited', 'submitted', 'manual', 'stale', 'unproven'];

type CellPattern = Pick<AdPattern, 'scope' | 'network_id' | 'podcast_name' | 'category' | 'created_by' | 'trust'
  | 'source' | 'community_removal_reason' | 'community_submit_result' | 'community_variant_id' | 'adsieveEditState'>
  & { dai_platform?: string | null };

export function patternStateItems(pattern: CellPattern, switchedOff: boolean): StateItem[] {
  const items = adSieveStateItems(pattern);
  if (switchedOff) {
    items.push({ key: 'not_used', label: 'Not used', node: (
      <Badge tone="warning" title={'"Use AdSieve patterns to find ads" is off'}>Not used</Badge>
    ) });
  }
  if (pattern.created_by === 'user') {
    items.push({ key: 'manual', label: 'Manual', node: <Badge tone="warning" title="Manual">Manual</Badge> });
  }
  if (isAdSievePattern(pattern) && pattern.trust === 'stale') {
    items.push({ key: 'stale', label: 'Stale', node: (
      <Badge tone="warning" title="Not matched locally in over 90 days and not re-confirmed by AdSieve in over a year">Stale</Badge>
    ) });
  } else if (isAdSievePattern(pattern) && pattern.trust === 'unproven') {
    items.push({ key: 'unproven', label: 'Unproven', node: (
      <Badge tone="neutral" title="Not yet matched locally; trust builds up as it confirms ads on your feeds">Unproven</Badge>
    ) });
  }
  return items.sort((a, b) => STATE_PRIORITY.indexOf(a.key) - STATE_PRIORITY.indexOf(b.key));
}

// Desktop Scope cell: scope and category badges, then the top state badge with a +N control for the rest.
export function PatternStateCell({ pattern, switchedOff }: { pattern: CellPattern; switchedOff: boolean }) {
  const [open, setOpen] = useState(false);
  const items = patternStateItems(pattern, switchedOff);
  const hidden = items.slice(1).map((item) => item.label).join(', ');
  const toggle = items.length > 1 && (
    <button
      type="button"
      aria-expanded={open}
      aria-label={open ? 'Show less' : `${items.length - 1} more: ${hidden}`}
      title={open ? 'Show less' : `${items.length - 1} more: ${hidden}`}
      onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
      className={`${tableActionBtn} ${btnOutline}`}
    >
      {open ? 'Show less' : `+${items.length - 1}`}
    </button>
  );
  return (
    <div className="flex flex-col items-start gap-1">
      <ScopeBadge pattern={pattern} />
      <SegmentCategoryBadge category={pattern.category} />
      {open ? (
        <>
          {items.map((item) => <span key={item.key} className="contents">{item.node}</span>)}
          {toggle}
        </>
      ) : items.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          {items[0].node}
          {toggle}
        </div>
      )}
    </div>
  );
}
