import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import StatTile from './StatTile';
import { Skeleton } from './Skeleton';
import QueryError from './QueryError';
import { NetworkStatusNote } from './NetworkStatusNote';
import { subHeading } from './pageStyles';
import { VOTE_REASON_LABELS } from './AdSieveVoteButtons';
import type { AdSieveStats } from '../api/stats';
import { getNetworkStats, NETWORK_STATS_KEY } from '../api/communityNetwork';
import { TIER_LABEL } from '../api/patterns';
import { getErrorMessage } from '../api/client';
import { formatDateShort, formatDateTime, formatDateTimeParts, formatElapsed, formatPercent, plural } from '../utils/format';
import { SEGMENT_CATEGORY_LABELS } from '../utils/segmentCategory';

const SETTINGS_LINK = '/settings#adsieve';
const TILE_GRID = 'grid grid-cols-1 sm:grid-cols-3 gap-3';
const NETWORK_GRID = 'grid grid-cols-2 lg:grid-cols-3 gap-3';

function labelFor(labels: Record<string, string>, key: string, fallback = key): string {
  return labels[key] ?? fallback;
}

const categoryLabel = (category: string | null) =>
  category ? labelFor(SEGMENT_CATEGORY_LABELS, category) : 'Uncategorized';

// Bars scale to the largest row; the count is also text so touch users never rely on the bar.
function BreakdownList({ label, items }: { label: string; items: { key: string; label: string; value: number; text: string }[] }) {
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

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-3">
      <h3 className={subHeading}>{title}</h3>
      {children}
    </div>
  );
}

const byCount = (counts: Record<string, number>) => Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));

// A titled breakdown; renders nothing when the server sent no rows.
function BreakdownSection({ title, label, items }: { title: string; label: string; items: { key: string; label: string; value: number; text: string }[] }) {
  if (items.length === 0) return null;
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      <BreakdownList label={label} items={items} />
    </div>
  );
}

function NetworkGroup() {
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: NETWORK_STATS_KEY, queryFn: getNetworkStats });
  const stats = data?.stats;
  let body: ReactNode;
  if (isLoading) {
    body = (
      <div role="status" aria-label="Loading network totals" aria-busy="true" className={NETWORK_GRID}>
        {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-20" />)}
      </div>
    );
  } else if (error && !data) {
    body = <QueryError title={`Could not load the network totals: ${getErrorMessage(error)}.`} onRetry={() => void refetch()} retrying={isFetching} retryLabel="Retry network totals" />;
  } else if (data && data.status !== 'ok') {
    body = <NetworkStatusNote status={data.status} what="network totals" />;
  } else if (stats) {
    // The server sorts oldest first and trims to seven days; the slice guards a longer array.
    const days = stats.addedPerDay.slice(-7);
    // The Contributors fallback can go once the required AdSieve contract is 0.18.0 or newer.
    const noActiveUsers = stats.activeUsers == null;
    const week = days.reduce((sum, d) => sum + d.patterns, 0);
    const change = stats.latestChange.at ? formatDateTimeParts(stats.latestChange.at) : null;
    body = (
      <>
        <div className={NETWORK_GRID}>
          <StatTile label="Patterns" value={stats.patterns.toLocaleString()} />
          <StatTile label="Sponsors" value={stats.sponsors.toLocaleString()} />
          <StatTile label="Shows" value={stats.shows.toLocaleString()} />
          <StatTile label={noActiveUsers ? 'Contributors' : 'Active users'} value={(noActiveUsers ? stats.contributors : stats.activeUsers!).toLocaleString()}
            hint={noActiveUsers ? undefined : 'Pattern or vote accepted'} />
          <StatTile label="Added in the last 7 days" value={week.toLocaleString()} hint="UTC days" />
          <StatTile label="Latest change" value={change?.date ?? '-'} hint={change?.time} />
        </div>
        <BreakdownSection title="Patterns added per day" label="Patterns added per day on the AdSieve network"
          items={days.map((d) => ({ key: d.date, label: formatDateShort(`${d.date}T12:00:00`), value: d.patterns, text: plural(d.patterns, 'pattern', true) }))} />
        <BreakdownSection title="By tier" label="AdSieve network patterns by tier"
          items={byCount(stats.byTier).map(([tier, n]) => ({ key: tier, label: labelFor(TIER_LABEL, tier), value: n, text: plural(n, 'pattern', true) }))} />
        <BreakdownSection title="By category" label="AdSieve network patterns by category"
          items={byCount(stats.byCategory).map(([category, n]) => ({ key: category, label: categoryLabel(category), value: n, text: plural(n, 'pattern', true) }))} />
      </>
    );
  }
  return (
    <Group title="Network">
      <p className="text-xs text-muted-foreground">
        Totals for the whole AdSieve network, not this instance.
        {data?.status === 'ok' && data.fetchedAt && <> As of {formatDateTime(data.fetchedAt)}.</>}
      </p>
      {body}
    </Group>
  );
}

export function AdSieveStatsPanel({ stats }: { stats: AdSieveStats }) {
  if (!stats.enabled) {
    return (
      <p className="text-sm text-muted-foreground">
        {stats.consent === 'neither'
          ? 'AdSieve is off on this instance, so there is nothing to show.'
          : 'You have not chosen whether to use AdSieve yet, so there is nothing to show.'}{' '}
        <Link to={SETTINGS_LINK} className="text-primary underline underline-offset-2">Open AdSieve settings</Link>.
      </p>
    );
  }
  const share = stats.patternMatchedAds > 0 ? formatPercent(stats.adsCut / stats.patternMatchedAds) : '-';
  const { contributed } = stats;
  return (
    <div className="space-y-6">
      <Group title="What AdSieve did for you">
        <div className={TILE_GRID}>
          <StatTile label="Ads cut by AdSieve patterns" value={plural(stats.adsCut, 'ad')} />
          <StatTile label="Time saved" value={formatElapsed(stats.secondsSaved)} hint="of ad audio cut" />
          <StatTile label="Share of pattern matches" value={share}
            hint={`${stats.adsCut} of ${plural(stats.patternMatchedAds, 'ad')} cut by a pattern`} />
        </div>
        {stats.since && <p className="text-xs text-muted-foreground">Ads are counted from {formatDateShort(stats.since)}.</p>}
      </Group>

      <Group title="Top sponsors matched">
        {stats.topSponsors.length === 0
          ? <p className="text-sm text-muted-foreground">No AdSieve pattern has cut an ad yet.</p>
          : <BreakdownList label="Top sponsors matched by AdSieve patterns"
              items={stats.topSponsors.map((s) => ({ key: s.sponsor, label: s.sponsor, value: s.ads, text: plural(s.ads, 'ad') }))} />}
      </Group>

      <Group title="Patterns from AdSieve">
        <div className={TILE_GRID}>
          <StatTile label="Patterns synced" value={plural(stats.patternsHeld, 'pattern')} />
          <StatTile label={stats.since ? `Matched since ${formatDateShort(stats.since)}` : 'Matched here'} value={plural(stats.patternsMatched, 'pattern')} />
          <StatTile label="Never matched" value={plural(stats.patternsNeverMatched, 'pattern')} />
        </div>
        {stats.since && <p className="text-xs text-muted-foreground">Matches are counted from {formatDateShort(stats.since)}, like the ads above. Never matched means no match on record at any date.</p>}
        {stats.patternsByCategory.length > 0 && (
          <BreakdownList label="Patterns synced by category"
            items={stats.patternsByCategory.map((c) => ({
              key: c.category ?? 'none', label: categoryLabel(c.category), value: c.patterns, text: plural(c.patterns, 'pattern'),
            }))} />
        )}
      </Group>

      {stats.contributing ? (
        <>
          <Group title="Votes you sent">
            <div className="grid grid-cols-2 gap-3">
              <StatTile label="Upvotes sent" value={plural(stats.upvotesSent, 'vote')} />
              <StatTile label="Downvotes sent" value={plural(stats.downvotesSent, 'vote')} />
            </div>
            {stats.downvoteReasons.length > 0 && (
              <BreakdownList label="Downvote reasons"
                items={stats.downvoteReasons.map((r) => ({
                  key: r.reason, label: labelFor(VOTE_REASON_LABELS, r.reason), value: r.votes, text: plural(r.votes, 'vote'),
                }))} />
            )}
          </Group>

          <Group title="Patterns you contributed">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              <StatTile label="Published" value={plural(contributed.created, 'pattern')} />
              <StatTile label="Sent as a variant" value={plural(contributed.variant, 'pattern')} />
              <StatTile label="Counted as an upvote" value={plural(contributed.duplicate, 'pattern')} hint="Already on AdSieve" />
              <StatTile label="Rejected" value={plural(contributed.rejected, 'pattern')} />
            </div>
          </Group>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">
          Contributing is off, so votes and contributions are not shown.{' '}
          <Link to={SETTINGS_LINK} className="text-primary underline underline-offset-2">Open AdSieve settings</Link>.
        </p>
      )}

      <Group title="Patterns you changed">
        <div className={TILE_GRID}>
          <StatTile label="Protected from sync" value={plural(stats.protectedPatterns, 'pattern')} />
          <StatTile label="Edited" value={plural(stats.editedPatterns, 'pattern')} />
          <StatTile label="Removed by the server since" value={plural(stats.removedAfterKeeping, 'pattern')} hint="Kept because you protected or edited them" />
        </div>
      </Group>

      <NetworkGroup />

      {stats.contributing && stats.since && (
        <p className="text-xs text-muted-foreground">
          Votes and contributions are counted from {formatDateShort(stats.since)}, including those your patterns already held.
          Each send counts once, so changing a vote adds to the other side.
        </p>
      )}
    </div>
  );
}
