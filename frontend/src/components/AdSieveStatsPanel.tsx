import { useMemo, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import StatTile from './StatTile';
import { Skeleton } from './Skeleton';
import QueryError from './QueryError';
import { NetworkStatusNote } from './NetworkStatusNote';
import { subHeading, TILE_GRID } from './pageStyles';
import { BreakdownList, COMPACT_GRID_3, CompactMetric, Group, SubPanel } from './StatsParts';
import { VOTE_REASON_LABELS } from './AdSieveVoteButtons';
import { useThemeColors } from '../hooks/useThemeColors';
import type { AdSieveStats } from '../api/stats';
import { getNetworkStats, NETWORK_STATS_KEY } from '../api/communityNetwork';
import { TIER_LABEL } from '../api/patterns';
import { getErrorMessage } from '../api/client';
import { formatDateShort, formatDateTime, formatDateTimeParts, formatElapsed, formatPercent, plural } from '../utils/format';
import { SEGMENT_CATEGORY_LABELS } from '../utils/segmentCategory';

const SETTINGS_LINK = '/settings#adsieve';
const NETWORK_GRID = 'grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3';

function labelFor(labels: Record<string, string>, key: string, fallback = key): string {
  return labels[key] ?? fallback;
}

const categoryLabel = (category: string | null) =>
  category ? labelFor(SEGMENT_CATEGORY_LABELS, category) : 'Uncategorized';

const byCount = (counts: Record<string, number>) => Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));

function ChangedPatternsPanel({ stats }: { stats: AdSieveStats }) {
  return (
    <SubPanel title="Patterns you changed">
      <div className={COMPACT_GRID_3}>
        <CompactMetric label="Protected from sync" value={stats.protectedPatterns.toLocaleString()} />
        <CompactMetric label="Edited" value={stats.editedPatterns.toLocaleString()} />
        <CompactMetric label="Removed by the server since" value={stats.removedAfterKeeping.toLocaleString()}
          hint="Kept because you protected or edited them" className="max-[459px]:col-span-2" />
      </div>
    </SubPanel>
  );
}

function NetworkGroup() {
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: NETWORK_STATS_KEY, queryFn: getNetworkStats });
  const theme = useThemeColors();
  const tooltipStyle = useMemo(() => ({
    contentStyle: {
      backgroundColor: theme.card,
      border: `1px solid ${theme.border}`,
      borderRadius: 8,
      color: theme.foreground,
    },
    labelStyle: { color: theme.foreground },
    itemStyle: { color: theme.foreground },
    cursor: { fill: theme.border, opacity: 0.3 },
  }), [theme.card, theme.border, theme.foreground]);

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
    body = <NetworkStatusNote status={data.status} what="network totals" plural />;
  } else if (stats) {
    const days = stats.addedPerDay;
    const week = days.reduce((sum, d) => sum + d.patterns, 0);
    const change = stats.latestChange.at ? formatDateTimeParts(stats.latestChange.at) : null;
    const tiers = byCount(stats.byTier);
    const categories = byCount(stats.byCategory);
    const breakdownCount = (days.length > 0 ? 1 : 0) + (tiers.length > 0 ? 1 : 0) + (categories.length > 0 ? 1 : 0);
    const breakdownGrid = breakdownCount >= 3
      ? 'grid grid-cols-1 lg:grid-cols-3 gap-4'
      : breakdownCount === 2
        ? 'grid grid-cols-1 lg:grid-cols-2 gap-4'
        : 'grid grid-cols-1 gap-4';
    const chartData = days.map((d) => ({
      date: d.date,
      label: new Date(`${d.date}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
      patterns: d.patterns,
    }));

    body = (
      <>
        <div className={NETWORK_GRID}>
          <StatTile label="Patterns" value={stats.patterns.toLocaleString()} />
          <StatTile label="Sponsors" value={stats.sponsors.toLocaleString()} />
          <StatTile label="Shows" value={stats.shows.toLocaleString()} />
          <StatTile label="Active users" value={stats.activeUsers.toLocaleString()} hint="Pattern or vote accepted" />
          <StatTile label="Added in the last 7 days" value={week.toLocaleString()} hint="UTC days" />
          <StatTile label="Latest change" value={change?.date ?? '-'} hint={change?.time} />
        </div>
        {breakdownCount > 0 && (
          <div className={breakdownGrid}>
            {days.length > 0 && (
              <SubPanel title="Patterns added per day" as="h4">
                <ResponsiveContainer width="100%" height={160}>
                  <BarChart data={chartData} margin={{ top: 4, right: 4, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke={theme.border} vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: theme.foreground, fontSize: 11 }} />
                    <YAxis allowDecimals={false} width={30} tick={{ fill: theme.foreground, fontSize: 11 }} />
                    <Tooltip {...tooltipStyle} />
                    <Bar dataKey="patterns" name="Patterns" fill={theme.primary} fillOpacity={0.85} radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
                <ul className="sr-only" aria-label="Patterns added per day on the AdSieve network">
                  {days.map((d) => (
                    <li key={d.date}>
                      {formatDateShort(`${d.date}T12:00:00`)}: {plural(d.patterns, 'pattern', true)}
                    </li>
                  ))}
                </ul>
              </SubPanel>
            )}
            {tiers.length > 0 && (
              <SubPanel title="By tier" as="h4">
                <BreakdownList label="AdSieve network patterns by tier"
                  items={tiers.map(([tier, n]) => ({ key: tier, label: labelFor(TIER_LABEL, tier), value: n, text: plural(n, 'pattern', true) }))} />
              </SubPanel>
            )}
            {categories.length > 0 && (
              <SubPanel title="By category" as="h4">
                <BreakdownList label="AdSieve network patterns by category"
                  items={categories.map(([category, n]) => ({ key: category, label: categoryLabel(category), value: n, text: plural(n, 'pattern', true) }))} />
              </SubPanel>
            )}
          </div>
        )}
      </>
    );
  }
  return (
    <div className="border-t border-border pt-5 space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className={subHeading}>Network</h3>
        <p className="text-xs text-muted-foreground">
          Totals for the whole AdSieve network, not this instance.
          {data?.status === 'ok' && data.fetchedAt && <> As of {formatDateTime(data.fetchedAt)}.</>}
        </p>
      </div>
      {body}
    </div>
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
  const hasCategories = stats.patternsByCategory.length > 0;
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Group title="What AdSieve did for you">
          <div className={TILE_GRID}>
            <StatTile label="Ads cut by AdSieve patterns" value={stats.adsCut.toLocaleString()} />
            <StatTile label="Time saved" value={formatElapsed(stats.secondsSaved)} hint="of ad audio cut" />
            <StatTile label="Share of pattern matches" value={share}
              hint={`${stats.adsCut.toLocaleString()} of ${plural(stats.patternMatchedAds, 'ad', true)} cut by a pattern`}
              className="max-lg:col-span-2" />
          </div>
          {stats.since && <p className="text-xs text-muted-foreground">Ads are counted from {formatDateShort(stats.since)}.</p>}
        </Group>

        <Group title="Patterns from AdSieve">
          <div className={TILE_GRID}>
            <StatTile label="Patterns synced" value={stats.patternsHeld.toLocaleString()} />
            <StatTile label={stats.since ? `Matched since ${formatDateShort(stats.since)}` : 'Matched here'}
              value={stats.patternsMatched.toLocaleString()} />
            <StatTile label="Never matched" value={stats.patternsNeverMatched.toLocaleString()} className="max-lg:col-span-2" />
          </div>
          {stats.since && (
            <p className="text-xs text-muted-foreground">
              Matches are counted from {formatDateShort(stats.since)}, like the ads above. Never matched means no match on record at any date.
            </p>
          )}
        </Group>
      </div>

      <div className={hasCategories ? 'grid grid-cols-1 lg:grid-cols-2 gap-4' : 'grid grid-cols-1 gap-4'}>
        <SubPanel title="Top sponsors matched">
          {stats.topSponsors.length === 0
            ? <p className="text-sm text-muted-foreground">No AdSieve pattern has cut an ad yet.</p>
            : <BreakdownList label="Top sponsors matched by AdSieve patterns"
                items={stats.topSponsors.map((s) => ({ key: s.sponsor, label: s.sponsor, value: s.ads, text: plural(s.ads, 'ad', true) }))} />}
        </SubPanel>

        {hasCategories && (
          <SubPanel title="Patterns synced by category">
            <BreakdownList label="Patterns synced by category"
              items={stats.patternsByCategory.map((c) => ({
                key: c.category ?? 'none', label: categoryLabel(c.category), value: c.patterns, text: plural(c.patterns, 'pattern', true),
              }))} />
          </SubPanel>
        )}
      </div>

      {stats.contributing ? (
        <div className="space-y-2">
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <SubPanel title="Votes you sent">
              <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                <CompactMetric label="Upvotes sent" value={stats.upvotesSent.toLocaleString()} />
                <CompactMetric label="Downvotes sent" value={stats.downvotesSent.toLocaleString()} />
              </div>
              {stats.downvoteReasons.length > 0 && (
                <div className="border-t border-border pt-3 space-y-2">
                  <p className="text-xs font-medium text-muted-foreground">Downvote reasons</p>
                  <BreakdownList label="Downvote reasons"
                    items={stats.downvoteReasons.map((r) => ({
                      key: r.reason, label: labelFor(VOTE_REASON_LABELS, r.reason), value: r.votes, text: plural(r.votes, 'vote', true),
                    }))} />
                </div>
              )}
            </SubPanel>

            <div className="flex flex-col gap-4">
              <SubPanel title="Patterns you contributed">
                <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4 gap-x-4 gap-y-3">
                  <CompactMetric label="Published" value={contributed.created.toLocaleString()} />
                  <CompactMetric label="Sent as a variant" value={contributed.variant.toLocaleString()} />
                  <CompactMetric label="Counted as an upvote" value={contributed.duplicate.toLocaleString()} hint="Already on AdSieve" />
                  <CompactMetric label="Rejected" value={contributed.rejected.toLocaleString()} />
                </div>
              </SubPanel>
              <ChangedPatternsPanel stats={stats} />
            </div>
          </div>

          {stats.since && (
            <p className="text-xs text-muted-foreground">
              Votes and contributions are counted from {formatDateShort(stats.since)}, including those your patterns already held.
              Each send counts once, so changing a vote adds to the other side.
            </p>
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <ChangedPatternsPanel stats={stats} />
          <SubPanel title="Contributing">
            <p className="text-sm text-muted-foreground">
              Contributing is off, so votes and contributions are not shown.{' '}
              <Link to={SETTINGS_LINK} className="text-primary underline underline-offset-2">Open AdSieve settings</Link>.
            </p>
          </SubPanel>
        </div>
      )}

      <NetworkGroup />
    </div>
  );
}
