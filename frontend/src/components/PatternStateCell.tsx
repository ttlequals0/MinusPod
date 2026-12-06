import { Fragment, memo, useMemo, useState } from 'react';
import type { AdPattern } from '../api/patterns';
import { isAdSievePattern } from '../api/patterns';
import { Badge } from './Badge';
import { ScopeBadge } from './ScopeBadge';
import { SegmentCategoryBadge } from './SegmentCategoryBadge';
import { adSieveStateItems, STATE_PRIORITY, type StateItem, type StateKey } from './AdSieveStateBadges';
import { trustBadgeItem } from './PatternTrustBadge';
import { btnOutline } from './buttonStyles';
import { tableActionBtn } from './rowActionStyles';

type CellPattern = Pick<AdPattern, 'scope' | 'network_id' | 'podcast_name' | 'category' | 'created_by' | 'trust'
  | 'source' | 'cleanup_queued' | 'community_removal_reason' | 'community_submit_result' | 'community_variant_id' | 'adsieveEditState'>
  & { dai_platform?: string | null };

// The mobile card lists its badges in this order instead of the table's priority order.
export const CARD_STATE_ORDER: readonly StateKey[] = ['queued', 'manual', 'stale', 'unproven', 'not_used', 'removed', 'edited', 'submitted', 'rejected'];

const QUEUED_TITLE = 'Not used for matching until Pattern Cleanup has reviewed it.';

// Neutral, not warning: nothing is wrong, the review just has not run yet.
export function CleanupQueuedBadge() {
  return <Badge tone="neutral" title={QUEUED_TITLE}>Waiting for review</Badge>;
}

const queuedItem = (): StateItem => ({ key: 'queued', label: 'Waiting for review', node: <CleanupQueuedBadge /> });

const notUsedItem = (): StateItem => ({ key: 'not_used', label: 'Not used', node: (
  <Badge tone="warning" title={'"Use AdSieve patterns to find ads" is off'}>Not used</Badge>
) });

const manualItem = (): StateItem => ({ key: 'manual', label: 'Manual', node: <Badge tone="warning" title="Manual">Manual</Badge> });

// The pattern's state badges in `order`; an unprotected AdSieve pattern is "not used" while `switchedOff`.
export function patternStateItems(pattern: CellPattern, switchedOff: boolean, order: readonly StateKey[] = STATE_PRIORITY): StateItem[] {
  const byKey = new Map<StateKey, StateItem>();
  for (const item of adSieveStateItems(pattern)) byKey.set(item.key, item);
  if (switchedOff) byKey.set('not_used', notUsedItem());
  if (pattern.created_by === 'user') byKey.set('manual', manualItem());
  if (pattern.cleanup_queued) byKey.set('queued', queuedItem());
  const trust = isAdSievePattern(pattern) ? trustBadgeItem(pattern.trust) : null;
  if (trust) byKey.set(trust.key, trust);
  return order.flatMap((key) => byKey.get(key) ?? []);
}

// Desktop Scope cell: scope and category badges, then the top state badge with a +N control for the rest.
export const PatternStateCell = memo(function PatternStateCell({ pattern, switchedOff }: { pattern: CellPattern; switchedOff: boolean }) {
  const [open, setOpen] = useState(false);
  const items = useMemo(() => patternStateItems(pattern, switchedOff), [pattern, switchedOff]);
  const toggleLabel = open ? 'Show less' : `${items.length - 1} more: ${items.slice(1).map((item) => item.label).join(', ')}`;
  return (
    <div className="flex flex-col items-start gap-1">
      <ScopeBadge pattern={pattern} />
      <SegmentCategoryBadge category={pattern.category} />
      {items.length > 0 && (
        // One stable tree so the toggle keeps keyboard focus; `contents` lets the expanded list stack in the column.
        <div className={open ? 'contents' : 'flex flex-wrap items-center gap-1'}>
          {(open ? items : items.slice(0, 1)).map((item) => <Fragment key={item.key}>{item.node}</Fragment>)}
          {items.length > 1 && (
            <button
              key="toggle"
              type="button"
              aria-expanded={open}
              aria-label={toggleLabel}
              title={toggleLabel}
              onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
              className={`${tableActionBtn} ${btnOutline}`}
            >
              {open ? 'Show less' : `+${items.length - 1}`}
            </button>
          )}
        </div>
      )}
    </div>
  );
});
