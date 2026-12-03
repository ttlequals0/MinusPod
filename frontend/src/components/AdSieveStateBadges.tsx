import { Badge } from './Badge';
import { PATTERN_SOURCE_COMMUNITY, type AdPattern } from '../api/patterns';

const REMOVAL_LABELS: Record<string, string> = {
  strikes: 'too many downvotes',
  withdrawn: 'withdrawn by its author',
  takedown: 'taken down',
  duplicate: 'duplicate',
  abuse: 'abuse',
  other: 'no longer listed',
};

type BadgePattern = Pick<AdPattern, 'source' | 'community_removal_reason' | 'community_submitted_at'
  | 'community_variant_id' | 'adsieveEditState'>;

export function hasAdSieveStateBadges(p: BadgePattern): boolean {
  if (p.source === PATTERN_SOURCE_COMMUNITY) {
    return !!p.community_removal_reason || p.adsieveEditState === 'edited' || !!p.community_variant_id;
  }
  return !!p.community_submitted_at;
}

// Sharing and removal state that sits beside the source chip; renders nothing for a pattern with none of it.
export function AdSieveStateBadges({ pattern }: { pattern: BadgePattern }) {
  if (!hasAdSieveStateBadges(pattern)) return null;
  if (pattern.source !== PATTERN_SOURCE_COMMUNITY) {
    return <Badge tone="blue" title="You shared this pattern with AdSieve">Submitted</Badge>;
  }
  const reason = pattern.community_removal_reason;
  return (
    <>
      {reason && (
        <Badge tone="warning" title="AdSieve removed this pattern. It stays here because it is protected or edited.">
          Removed from AdSieve: {REMOVAL_LABELS[reason] ?? reason}
        </Badge>
      )}
      {pattern.adsieveEditState === 'edited' && (
        <Badge tone="purple" title="You changed this pattern after it was synced">Edited</Badge>
      )}
      {pattern.community_variant_id && (
        <Badge tone="blue" title="You shared your edited version with AdSieve">Submitted as a variant</Badge>
      )}
    </>
  );
}
