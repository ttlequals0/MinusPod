import { Badge } from './Badge';
import { isAdSievePattern, isEditedAdSieve, type AdPattern } from '../api/patterns';

const REMOVAL_REASONS: Record<string, { label: string; detail: string }> = {
  strikes: { label: 'Removed: downvotes', detail: 'too many downvotes' },
  withdrawn: { label: 'Removed: withdrawn', detail: 'withdrawn by its author' },
  takedown: { label: 'Removed: takedown', detail: 'taken down' },
  duplicate: { label: 'Removed: duplicate', detail: 'duplicate' },
  abuse: { label: 'Removed: abuse', detail: 'abuse' },
  other: { label: 'Removed', detail: 'no longer listed' },
};
const UNKNOWN_REMOVAL = REMOVAL_REASONS.other;

type BadgePattern = Pick<AdPattern, 'source' | 'community_removal_reason' | 'community_submit_result'
  | 'community_variant_id' | 'adsieveEditState'>;

const SENT_RESULTS = ['created', 'variant', 'duplicate', 'confirmed_existing'];

const SENT_TITLES: Record<string, string> = {
  created: 'You submitted this pattern to AdSieve',
  variant: 'You submitted this pattern to AdSieve as a variant of one it already had',
  duplicate: 'AdSieve already had this pattern, so your copy counted as an upvote',
  confirmed_existing: 'AdSieve already had this pattern, so it was counted as an upvote',
};

export function hasAdSieveStateBadges(p: BadgePattern): boolean {
  const result = p.community_submit_result;
  if (isAdSievePattern(p)) {
    return !!p.community_removal_reason || isEditedAdSieve(p) || !!p.community_variant_id
      || !!result;
  }
  return !!result;
}

// Sharing and removal state that sits beside the source chip; renders nothing for a pattern with none of it.
export function AdSieveStateBadges({ pattern }: { pattern: BadgePattern }) {
  if (!hasAdSieveStateBadges(pattern)) return null;
  const result = pattern.community_submit_result;
  const sentAsVariant = result === 'variant' || !!pattern.community_variant_id;
  const sent = !!result && SENT_RESULTS.includes(result);
  const sentBadge = sent || pattern.community_variant_id ? (
    <Badge tone="blue" title={SENT_TITLES[sentAsVariant ? 'variant' : result ?? 'created']}>
      {sentAsVariant ? 'Submitted as a variant' : 'Submitted'}
    </Badge>
  ) : null;
  const rejectedBadge = result === 'rejected' ? (
    <Badge tone="warning" title="AdSieve did not accept this pattern. Edit it and submit it again.">
      Rejected by AdSieve
    </Badge>
  ) : null;
  if (!isAdSievePattern(pattern)) {
    return <>{sentBadge}{rejectedBadge}</>;
  }
  const reason = pattern.community_removal_reason;
  const removal = reason ? REMOVAL_REASONS[reason] ?? UNKNOWN_REMOVAL : null;
  return (
    <>
      {removal && (
        <Badge tone="warning"
          title={`AdSieve removed this pattern (${removal.detail}). It stays here because it is protected or edited.`}>
          {removal.label}
        </Badge>
      )}
      {isEditedAdSieve(pattern) && (
        <Badge tone="purple" title="You changed this pattern after it was synced">Edited</Badge>
      )}
      {sentBadge}
      {rejectedBadge}
    </>
  );
}
