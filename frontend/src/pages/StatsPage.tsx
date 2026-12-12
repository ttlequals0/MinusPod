import { pageHeader, pageTitle, cardTitle, sectionPad, summaryValue } from '../components/pageStyles';
import { Fragment, useState, useMemo, useSyncExternalStore, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useUrlParams } from '../hooks/useUrlParams';
import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Cell,
} from 'recharts';
import {
  getDashboardStats, getStatsByDay, getStatsByPodcast, getReviewerStats, getAddressingStats, getCleanupStats,
  getModelUsageStats, getEpisodeCostStats, getEpisodeCostRuns, getLedgerFilterOptions,
  getSpendAttempts, getSystemOneStats, getLlmStats, getAudioMatchingStats, getAdSieveStats, getSponsorBlockStats, ModelUsageQueryParams, EpisodeCostQueryParams,
} from '../api/stats';
import ProcessingRunsTable from '../components/ProcessingRunsTable';
import { getCueAggregateStats } from '../api/cueDetections';
import { feedsQueryOptions } from '../api/feeds';
import { feedDisplayTitle } from '../utils/feedTitle';
import { cacheHit, formatCost, formatDateTime, formatElapsed, formatTokenCount } from '../utils/format';
import { resolveWeekStart, rotateWeek, useDisplayPrefs } from '../utils/displayPrefs';
import { Skeleton, SkeletonStatCards, SkeletonChart, SkeletonRows } from '../components/Skeleton';
import { useThemeColors } from '../hooks/useThemeColors';
import { Pagination } from '../components/Pagination';
import { SortHeader, useSortState } from '../components/SortHeader';
import DisclosureButton from '../components/DisclosureButton';
import CostAmount from '../components/CostAmount';
import DateField from '../components/DateField';
import { selectBase, filterGrid, filterLabel, filterControl } from '../components/fieldStyles';
import { tableLink, tableCard, tableHead, th, thRight, tableBody, tableRow, td, tdMuted, tdNum, tdEmpty, rowCard, cardGrid } from '../components/tableStyles';
import { SLOT_LABELS } from '../api/types';
import { ArrowDown, ArrowUp } from 'lucide-react';
import { tabStrip, tabItem } from '../components/PageTabs';
import StatTile from '../components/StatTile';
import { AdSieveStatsPanel } from '../components/AdSieveStatsPanel';
import { SponsorBlockStatsPanel } from '../components/SponsorBlockStatsPanel';
import { btnBase, btnSecondary } from '../components/buttonStyles';
import { badgeBase, tint } from '../components/badgeStyles';
import { getErrorMessage } from '../api/client';
import { useLlmEnabled } from '../hooks/useLlmEnabled';
import { LLM_DISABLED_REASON } from './settings/LlmGate';
import { IS_DEMO } from '../demo/flag';
import { CleanupStatsUsage, EpisodeCostStat, ModelUsageSortField, EpisodeCostSortField, ModelUsageStat, SpendAttempt } from '../api/types';

const CLEANUP_ACTION_LABELS: Record<string, string> = {
  trim: 'Trims', split: 'Splits', rename: 'Sponsor renames',
  retire: 'Retirements', flag: 'Flags', category: 'Category changes',
  unnamed_sponsor: 'Sponsor removals',
};

type PodcastSortField = 'podcastTitle' | 'episodeCount' | 'runCount' | 'totalAds' | 'avgAds' | 'avgTimeSavedSeconds' | 'avgEpisodeLengthSeconds' | 'totalCost' | 'avgTokensPerEpisode';

function SortDirButton({ sortDir, onClick, noun }: { sortDir: 'asc' | 'desc'; onClick: () => void; noun?: string }) {
  const current = sortDir === 'asc' ? 'Ascending' : 'Descending';
  const target = sortDir === 'asc' ? 'descending' : 'ascending';
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={`${current}, switch to ${target}${noun ? ` (${noun})` : ''}`}
      className={`${btnBase} ${btnSecondary} min-w-11 shrink-0`}
    >
      {sortDir === 'asc' ? <ArrowUp className="w-4 h-4" aria-hidden="true" /> : <ArrowDown className="w-4 h-4" aria-hidden="true" />}
      <span className="text-xs sm:text-sm">{current}</span>
    </button>
  );
}

// Label + value only, no background used inside an already-shaded parent
// (e.g. the addressing-mode card), where a second background would nest a
// card inside a card.
function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="flex min-w-0 flex-col">
      <p className="flex-1 text-xs text-muted-foreground">{label}</p>
      <p className={`${summaryValue} text-foreground`}>{value}</p>
    </div>
  );
}

const LEDGER_LIMIT = 20;

// Spend filters, sort and page live in the URL so a cost investigation can be
// reloaded or handed to someone else. Values equal to the default are left
// out of the query rather than written into it.
const STATS_PARAM_DEFAULTS = {
  podcast: '', from: '', to: '', provider: '', model: '',
  muSort: 'knownCostUsd', muDir: 'desc', muPage: '1',
  ecSort: 'lastActivityAt', ecDir: 'desc', ecPage: '1',
} as const;

// Option list that always contains the current selection, so a filter whose
// value has no data in the selected scope is still shown as selected.
function withSelection(options: string[], selected: string): { value: string; inScope: boolean }[] {
  const rows = options.map((value) => ({ value, inScope: true }));
  if (selected && !options.includes(selected)) {
    rows.unshift({ value: selected, inScope: false });
  }
  return rows;
}

function modelUsageKey(stat: ModelUsageStat): string {
  return `${stat.provider}::${stat.model}`;
}

function requestCount(n: number): string {
  return `${n} ${n === 1 ? 'request' : 'requests'}`;
}

function formatMs(value: number | null): string {
  return value === null ? 'Unknown' : `${value.toLocaleString()} ms`;
}

// Counts the calls that were billable but came back without a price, so an
// unpriced model reads as a coverage gap rather than as $0 spent.
function formatCoverage(calls: number, unknownCostCount: number): string {
  if (unknownCostCount === 0) return 'Fully priced';
  return `${unknownCostCount} of ${calls} calls unpriced`;
}

// Failed list query: an empty table would otherwise read as "no spend".
function QueryErrorPanel({ message, onRetry, retryLabel = 'Retry' }: { message: string; onRetry: () => void; retryLabel?: string }) {
  return (
    <div role="alert" className="bg-destructive/10 text-destructive rounded-lg p-3 mb-3 flex flex-wrap items-center justify-between gap-3">
      <span className="text-sm">{message}</span>
      <button
        type="button"
        onClick={onRetry}
        className={`${btnBase} ${btnSecondary}`}
      >
        {retryLabel}
      </button>
    </div>
  );
}

// Tile skeletons while a stats card loads, or the retry panel when it failed; `what` names it in both messages.
function StatTilesState({ what, loading, error, onRetry, tiles, grid }: {
  what: string; loading: boolean; error: unknown; onRetry: () => void; tiles: number; grid: string;
}) {
  if (loading) {
    return (
      <div role="status" aria-label={`Loading ${what}`} aria-busy="true" className={grid}>
        {Array.from({ length: tiles }, (_, i) => <Skeleton key={i} className="h-20" />)}
      </div>
    );
  }
  if (!error) return null;
  return <QueryErrorPanel message={`Could not load ${what}: ${getErrorMessage(error)}.`} onRetry={onRetry} retryLabel={`Retry ${what}`} />;
}

function ModelUsageDetail({ stat }: { stat: ModelUsageStat }) {
  // Row-major order that fills two columns: episodes/input/output left, cache right.
  const entries: [string, string | number][] = [
    ['Distinct episodes', stat.distinctEpisodes],
    ['Cache read', formatTokenCount(stat.cacheReadTokens)],
    ['Input tokens', formatTokenCount(stat.inputTokens)],
    ['Cache write', formatTokenCount(stat.cacheWriteTokens)],
    ['Output tokens', formatTokenCount(stat.outputTokens)],
    ['Cache hit rate', cacheHit(stat.cacheReadTokens, stat.cacheWriteTokens, stat.inputTokens).text || '-'],
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 text-xs">
      {entries.map(([label, value]) => (
        <div key={label}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="text-foreground">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function ModelUsageTable({
  items, sortField, sortDir, onSort, expanded, onToggle,
}: {
  items: ModelUsageStat[];
  sortField: ModelUsageSortField;
  sortDir: 'asc' | 'desc';
  onSort: (field: ModelUsageSortField) => void;
  expanded: Set<string>;
  onToggle: (key: string) => void;
}) {
  return (
    <>
      <div className={`hidden sm:block ${tableCard}`}>
        <div role="region" aria-label="Statistics table; scroll for more columns" tabIndex={0} className="overflow-x-auto">
          <table aria-label="Provider and model usage" className="w-full">
            <thead className={tableHead}>
              <tr>
                <th className="w-8 px-2" aria-hidden="true" />
                <SortHeader field="provider" label="Provider" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="model" label="Model" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="calls" label="Calls" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="cacheHitRate" label="Cache hit" align="right" className="px-4 whitespace-nowrap" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="knownCostUsd" label="Known cost" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="unknownCostCount" label="Coverage" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
              </tr>
            </thead>
            <tbody className={tableBody}>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={7} className={tdEmpty}>
                    No model usage matches these filters.
                  </td>
                </tr>
              ) : items.map((stat) => {
                const key = modelUsageKey(stat);
                const isOpen = expanded.has(key);
                const hit = cacheHit(stat.cacheReadTokens, stat.cacheWriteTokens, stat.inputTokens);
                const label = isOpen
                  ? `Hide usage detail for ${stat.provider} ${stat.model}`
                  : `Show usage detail for ${stat.provider} ${stat.model}`;
                return (
                  <Fragment key={key}>
                    <tr className={tableRow}>
                      <td className="pl-4 py-3">
                        <DisclosureButton expanded={isOpen} onToggle={() => onToggle(key)} label={label} />
                      </td>
                      <td className={`${td} text-foreground`}>{stat.provider}</td>
                      <td className={`${td} text-foreground`}>{stat.model}</td>
                      <td className={tdNum}>{stat.calls}</td>
                      <td className={tdNum}
                          title={hit.title}>
                        {hit.text || '-'}
                      </td>
                      <td className={tdNum}>
                        <CostAmount amount={parseFloat(stat.knownCostUsd)} unpricedCount={stat.unknownCostCount} />
                      </td>
                      <td className={tdNum}>{formatCoverage(stat.calls, stat.unknownCostCount)}</td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-muted/20">
                        <td colSpan={7} className="px-4 py-3">
                          <ModelUsageDetail stat={stat} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="sm:hidden space-y-3">
        <div className="flex items-center gap-2">
          <span className="text-sm text-muted-foreground shrink-0">Sort by</span>
          <select
            aria-label="Sort model usage by"
            value={sortField}
            onChange={(e) => onSort(e.target.value as ModelUsageSortField)}
            className={`flex-1 min-w-0 ${selectBase}`}
          >
            <option value="provider">Provider</option>
            <option value="model">Model</option>
            <option value="calls">Calls</option>
            <option value="cacheHitRate">Cache hit</option>
            <option value="knownCostUsd">Known spend</option>
            <option value="unknownCostCount">Unpriced calls</option>
          </select>
          <SortDirButton sortDir={sortDir} onClick={() => onSort(sortField)} noun="model usage" />
        </div>
        {items.length === 0 ? (
          <div className={`${rowCard} p-8 text-center text-muted-foreground`}>
            No model usage matches these filters.
          </div>
        ) : items.map((stat) => {
          const key = modelUsageKey(stat);
          const isOpen = expanded.has(key);
          const label = isOpen ? 'Hide usage detail' : 'Show usage detail';
          const hit = cacheHit(stat.cacheReadTokens, stat.cacheWriteTokens, stat.inputTokens);
          return (
            <div key={key} className={rowCard}>
              <div className="mb-2">
                <p className="text-sm font-semibold text-foreground break-words">{stat.provider} / {stat.model}</p>
                <p className="mt-1.5 text-sm text-muted-foreground text-right">
                  <CostAmount amount={parseFloat(stat.knownCostUsd)} unpricedCount={stat.unknownCostCount} />
                </p>
              </div>
              <div className="grid grid-cols-3 text-xs text-muted-foreground">
                <span>{stat.calls} calls</span>
                <span className="text-center" title={hit.title}>
                  Cache hit {hit.text || '-'}
                </span>
                <span className="text-right">{formatCoverage(stat.calls, stat.unknownCostCount)}</span>
              </div>
              <div className="mt-2">
                <DisclosureButton expanded={isOpen} onToggle={() => onToggle(key)} label={label} showLabel />
              </div>
              {isOpen && (
                <div className="mt-2">
                  <ModelUsageDetail stat={stat} />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}

// Columns of the contributing-calls panel below. One definition drives the
// table and the stacked rows so the two layouts cannot drift.
const ATTEMPT_COLUMNS: {
  label: string; align: 'left' | 'right'; render: (a: SpendAttempt) => ReactNode;
  breakable?: boolean;
  title?: (a: SpendAttempt) => string | undefined;
}[] = [
  { label: 'Phase', align: 'left', breakable: true,
    render: (a) => `${a.phase}${a.invokingPass ? ` (pass ${a.invokingPass})` : ''}` },
  { label: 'Provider', align: 'left', breakable: true,
    render: (a) => `${a.provider} / ${SLOT_LABELS[a.credentialSlot as keyof typeof SLOT_LABELS] ?? a.credentialSlot}` },
  { label: 'Model', align: 'left', breakable: true, render: (a) => a.returnedModel ?? a.model },
  { label: 'Status', align: 'left', render: (a) => a.status === 'inconclusive'
    ? <span className={`${badgeBase} ${tint.neutral}`}>Abstained</span>
    : a.status },
  { label: 'Tokens', align: 'right',
    render: (a) => formatTokenCount((a.inputTokens ?? 0) + (a.outputTokens ?? 0)) },
  { label: 'Cache hit', align: 'right',
    render: (a) => cacheHit(a.cacheReadTokens ?? 0, a.cacheWriteTokens ?? 0, a.inputTokens ?? 0).text || '-',
    title: (a) => cacheHit(a.cacheReadTokens ?? 0, a.cacheWriteTokens ?? 0, a.inputTokens ?? 0).title },
  { label: 'Cost', align: 'right',
    render: (a) => (a.costUsd == null ? 'Unknown' : formatCost(parseFloat(a.costUsd))) },
  { label: 'When', align: 'left', render: (a) => formatDateTime(a.finalizedAt ?? a.createdAt) },
];

// The ledger rows one Incomplete amount was summed from, so an unpriced call
// can be named rather than left as a gap in a total.
function SpendAttemptsPanel({ slug, episodeId }: { slug: string; episodeId: string }) {
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['spend-attempts', slug, episodeId],
    queryFn: () => getSpendAttempts({ slug, episodeId }),
  });
  if (isLoading) return <p className="text-sm text-muted-foreground">Loading contributing calls...</p>;
  if (isError || !data) {
    return <QueryErrorPanel message="Could not load the contributing calls." onRetry={() => { void refetch(); }} />;
  }
  if (data.attempts.length === 0) {
    return <p className="text-sm text-muted-foreground">No recorded calls for this episode.</p>;
  }
  const cell = (align: 'left' | 'right') =>
    `py-1 pr-3 ${align === 'right' ? 'text-right tabular-nums' : 'text-left'}`;
  return (
    <div className="text-xs">
      <p className="text-muted-foreground mb-2">
        {data.unknownCostCount} of {data.total} calls have no recorded price. Known spend{' '}
        {formatCost(parseFloat(data.knownCostUsd))}.
        {data.truncated && ' Only the first 200 calls are listed; the totals cover them all.'}
      </p>
      <div role="region" aria-label="Contributing calls; scroll for more columns" tabIndex={0} className="hidden sm:block overflow-x-auto">
        <table aria-label="Contributing calls" className="w-full">
          <thead>
            <tr className="text-muted-foreground">
              {ATTEMPT_COLUMNS.map((c) => (
                <th key={c.label} className={`font-medium whitespace-nowrap ${cell(c.align)}`}>{c.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.attempts.map((a) => (
              <tr key={a.attemptId} className="border-t border-border/40">
                {ATTEMPT_COLUMNS.map((c) => (
                  <td key={c.label} title={c.title?.(a)} className={`${cell(c.align)} ${c.breakable ? 'break-all' : 'whitespace-nowrap'}`}>{c.render(a)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="sm:hidden space-y-2">
        {data.attempts.map((a) => (
          <dl key={a.attemptId} className="rounded border border-border/40 p-2 space-y-0.5">
            {ATTEMPT_COLUMNS.map((c) => (
              <div key={c.label} className="flex justify-between gap-2">
                <dt className="text-muted-foreground shrink-0">{c.label}</dt>
                <dd title={c.title?.(a)} className={`break-all ${c.align === 'right' ? 'tabular-nums' : ''}`}>{c.render(a) || '-'}</dd>
              </div>
            ))}
          </dl>
        ))}
      </div>
    </div>
  );
}

// Collapsed row summary: the most-expensive model first, then a +N count of
// the rest. Full list stays in the title tooltip.
function ModelsSummary({ stat }: { stat: EpisodeCostStat }) {
  if (stat.modelsUsed.length === 0) return <span>None recorded</span>;
  const top = stat.topModel || stat.modelsUsed[0];
  const extra = stat.modelsUsed.length - 1;
  return (
    <span title={stat.modelsUsed.join(', ')}>
      {top}{extra > 0 && <span className="text-muted-foreground"> +{extra}</span>}
    </span>
  );
}

// The run/phase breakdown shown when an episode-costs row is expanded. Reuses
// the episode page's ProcessingRunsTable so both surfaces are identical.
function EpisodeRunsDetail({ slug, episodeId }: { slug: string; episodeId: string }) {
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['episode-cost-runs', slug, episodeId],
    queryFn: () => getEpisodeCostRuns(slug, episodeId),
  });
  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Loading run breakdown...</p>;
  }
  if (isError) {
    return <QueryErrorPanel message="Could not load the run breakdown." onRetry={() => refetch()} />;
  }
  const runs = data?.runs ?? [];
  if (runs.length === 0) {
    return <p className="text-sm text-muted-foreground">No recorded runs for this episode.</p>;
  }
  return <ProcessingRunsTable runs={runs} />;
}

// Mobile cards have no column headers, so the same sort fields the desktop
// table exposes are offered through a select.
const EPISODE_COST_SORT_OPTIONS: { field: EpisodeCostSortField; label: string }[] = [
  { field: 'lastActivityAt', label: 'Last activity' },
  { field: 'podcastTitle', label: 'Podcast' },
  { field: 'episodeTitle', label: 'Episode' },
  { field: 'runCount', label: 'Runs' },
  { field: 'latestRunCostUsd', label: 'Latest run cost' },
  { field: 'cumulativeCostUsd', label: 'Cumulative cost' },
];

function episodeCostKey(stat: EpisodeCostStat): string {
  return `${stat.podcastSlug}-${stat.episodeId}`;
}

function EpisodeCostTable({
  items, sortField, sortDir, onSort, expanded, onToggle,
}: {
  items: EpisodeCostStat[];
  sortField: EpisodeCostSortField;
  sortDir: 'asc' | 'desc';
  onSort: (field: EpisodeCostSortField) => void;
  expanded: Set<string>;
  onToggle: (key: string) => void;
}) {
  const [attemptRows, toggleAttemptRows] = useExpandedKeys();
  return (
    <>
      <div className={`hidden xl:block ${tableCard}`}>
        <div role="region" aria-label="Statistics table; scroll for more columns" tabIndex={0} className="overflow-x-auto">
          <table aria-label="Episode costs" className="w-full">
            <thead className={tableHead}>
              <tr>
                <th className="w-8 px-2" aria-hidden="true" />
                <SortHeader field="podcastTitle" label="Podcast" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="episodeTitle" label="Episode" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <th className={th}>
                  Models used
                </th>
                <SortHeader field="runCount" label="Runs" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="latestRunCostUsd" label="Latest run" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="cumulativeCostUsd" label="Cumulative" align="right" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
                <SortHeader field="lastActivityAt" label="Last activity" sortField={sortField} sortDirection={sortDir} onSort={onSort} />
              </tr>
            </thead>
            <tbody className={tableBody}>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={8} className={tdEmpty}>
                    No episode costs match these filters.
                  </td>
                </tr>
              ) : items.map((stat) => {
                const key = episodeCostKey(stat);
                const isOpen = expanded.has(key);
                const label = isOpen
                  ? `Hide run breakdown for ${stat.episodeTitle}`
                  : `Show run breakdown for ${stat.episodeTitle}`;
                return (
                  <Fragment key={key}>
                    <tr className={tableRow}>
                      <td className="pl-4 py-3">
                        <DisclosureButton expanded={isOpen} onToggle={() => onToggle(key)} label={label} />
                      </td>
                      <td className={td}>
                        <Link to={`/feeds/${stat.podcastSlug}`} className={`${tableLink} text-sm truncate max-w-[150px] block`} title={stat.podcastTitle}>
                          {stat.podcastTitle}
                        </Link>
                      </td>
                      <td className={td}>
                        <Link to={`/feeds/${stat.podcastSlug}/episodes/${stat.episodeId}`} className={`${tableLink} text-sm truncate max-w-[200px] block`} title={stat.episodeTitle}>
                          {stat.episodeTitle}
                        </Link>
                      </td>
                      <td className={`${tdMuted} truncate max-w-[160px]`}>
                        <ModelsSummary stat={stat} />
                      </td>
                      <td className={tdNum}>{stat.runCount}</td>
                      <td className={tdNum}>
                        <CostAmount amount={parseFloat(stat.latestRunCostUsd)} unpriced={stat.latestRunUnknownCount > 0} unpricedCount={stat.latestRunUnknownCount} />
                      </td>
                      <td className={tdNum}>
                        <CostAmount
                          amount={parseFloat(stat.cumulativeCostUsd)}
                          unpriced={stat.hasUnknownCost}
                          unpricedCount={stat.unknownCostCount}
                          onInspect={() => toggleAttemptRows(key)}
                          inspectExpanded={attemptRows.has(key)}
                        />
                      </td>
                      <td className={`${tdMuted} whitespace-nowrap tabular-nums`}>{formatDateTime(stat.lastActivityAt)}</td>
                    </tr>
                    {attemptRows.has(key) && (
                      <tr className="bg-muted/20">
                        <td colSpan={8} className="px-4 py-3">
                          <SpendAttemptsPanel slug={stat.podcastSlug} episodeId={stat.episodeId} />
                        </td>
                      </tr>
                    )}
                    {isOpen && (
                      <tr className="bg-muted/20">
                        <td colSpan={8} className="px-4 py-3">
                          <EpisodeRunsDetail slug={stat.podcastSlug} episodeId={stat.episodeId} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="xl:hidden space-y-3">
        <div className="flex items-center gap-2">
          <span className="text-sm text-muted-foreground shrink-0">Sort by</span>
          <select
            aria-label="Sort episode costs by"
            value={sortField}
            onChange={(e) => onSort(e.target.value as EpisodeCostSortField)}
            className={`flex-1 min-w-0 ${selectBase}`}
          >
            {EPISODE_COST_SORT_OPTIONS.map((option) => (
              <option key={option.field} value={option.field}>{option.label}</option>
            ))}
          </select>
          <SortDirButton sortDir={sortDir} onClick={() => onSort(sortField)} />
        </div>
        <div className={cardGrid}>
          {items.length === 0 ? (
            <div className={`${rowCard} min-[600px]:col-span-2 p-8 text-center text-muted-foreground`}>
              No episode costs match these filters.
            </div>
          ) : items.map((stat) => {
            const key = episodeCostKey(stat);
            const isOpen = expanded.has(key);
            const label = isOpen ? 'Hide run breakdown' : 'Show run breakdown';
            return (
              <div key={key} className={isOpen ? `${rowCard} min-[600px]:col-span-2` : rowCard}>
                <Link to={`/feeds/${stat.podcastSlug}`} className={`${tableLink} text-sm font-medium truncate block`} title={stat.podcastTitle}>
                  {stat.podcastTitle}
                </Link>
                <Link to={`/feeds/${stat.podcastSlug}/episodes/${stat.episodeId}`} className={`${tableLink} text-sm block truncate mb-2`} title={stat.episodeTitle}>
                  {stat.episodeTitle}
                </Link>
                <p className="text-xs text-muted-foreground truncate mb-1">
                  Models: <ModelsSummary stat={stat} />
                </p>
                <div className="flex items-center gap-4 text-xs text-muted-foreground flex-wrap">
                  <span>{stat.runCount} runs</span>
                  <span>Latest: <CostAmount amount={parseFloat(stat.latestRunCostUsd)} unpriced={stat.latestRunUnknownCount > 0} unpricedCount={stat.latestRunUnknownCount} /></span>
                  <span>Cumulative: <CostAmount
                    amount={parseFloat(stat.cumulativeCostUsd)}
                    unpriced={stat.hasUnknownCost}
                    unpricedCount={stat.unknownCostCount}
                    onInspect={() => toggleAttemptRows(key)}
                    inspectExpanded={attemptRows.has(key)}
                  /></span>
                  <span>{formatDateTime(stat.lastActivityAt)}</span>
                </div>
                {attemptRows.has(key) && (
                  <div className="mt-2">
                    <SpendAttemptsPanel slug={stat.podcastSlug} episodeId={stat.episodeId} />
                  </div>
                )}
                <div className="mt-2">
                  <DisclosureButton expanded={isOpen} onToggle={() => onToggle(key)} label={label} showLabel />
                </div>
                {isOpen && (
                  <div className="mt-2">
                    <EpisodeRunsDetail slug={stat.podcastSlug} episodeId={stat.episodeId} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </>
  );
}

// Expansion state for one table's rows, keyed by row id.
function useExpandedKeys(): [Set<string>, (key: string) => void] {
  const [keys, setKeys] = useState<Set<string>>(new Set());
  const toggle = (key: string) => setKeys((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  return [keys, toggle];
}

// Near-miss series colour, shared by the cue histogram bars and their legend swatch.
const NEAR_MISS_COLOR = '#f59e0b';
const NEAR_MISS_OPACITY = 0.7;
const NARROW_QUERY = '(max-width: 639px)';
const subscribeNarrow = (cb: () => void) => {
  const mq = window.matchMedia(NARROW_QUERY);
  mq.addEventListener('change', cb);
  return () => mq.removeEventListener('change', cb);
};
const isNarrow = () => typeof window.matchMedia === 'function' && window.matchMedia(NARROW_QUERY).matches;

export default function StatsPage() {
  const llmEnabled = useLlmEnabled();
  const theme = useThemeColors();
  const narrow = useSyncExternalStore(typeof window.matchMedia === 'function' ? subscribeNarrow : () => () => {}, isNarrow);
  const podcastLabelMax = narrow ? 13 : 15;
  const [podcastFilter, setPodcastFilter] = useState('');

  // itemStyle matters: without it the value line keeps recharts' dark default
  // and is unreadable on the dark card. cursor replaces the default light grey
  // rect, which read as a second bar rather than a hover highlight (#592).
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

  const { data: feeds } = useQuery({ ...feedsQueryOptions, select: (r) => r.feeds });

  const { data: dashboard, isLoading: dashLoading } = useQuery({
    queryKey: ['stats-dashboard', podcastFilter],
    queryFn: () => getDashboardStats(podcastFilter || undefined),
  });

  const { data: byDay, isLoading: dayLoading } = useQuery({
    queryKey: ['stats-by-day', podcastFilter],
    queryFn: () => getStatsByDay(podcastFilter || undefined),
  });
  // Subscribing re-renders the page (dates, week start) when the display settings change.
  const { weekStart } = useDisplayPrefs();
  const weekDays = byDay?.days ? rotateWeek(byDay.days, resolveWeekStart(weekStart)) : undefined;

  // Defer until the dashboard query confirms there are reviews to summarize; avoids a wasted round-trip on
  // every mount when the reviewer (off by default) has never run.
  const { data: reviewer } = useQuery({
    queryKey: ['stats', 'reviewer', podcastFilter],
    queryFn: () => getReviewerStats(podcastFilter || undefined),
    enabled: !!dashboard,
  });

  const { data: byPodcast, isLoading: podLoading } = useQuery({
    queryKey: ['stats-by-podcast'],
    queryFn: getStatsByPodcast,
  });

  // Same defer-until-dashboard pattern as the reviewer query above.
  const { data: addressing } = useQuery({
    queryKey: ['stats', 'addressing', podcastFilter],
    queryFn: () => getAddressingStats(podcastFilter || undefined),
    enabled: !!dashboard,
  });

  // Global cue telemetry (thresholds tuning). Deferred behind the dashboard so
  // the page does not fetch it before there is anything to show.
  const { data: cueStats } = useQuery({
    queryKey: ['stats', 'cue-aggregate'],
    queryFn: getCueAggregateStats,
    enabled: !!dashboard,
  });

  // Merge the match-score and near-miss histograms onto one score axis so both
  // series render as grouped bars per bucket.
  const cueHistogram = useMemo(() => {
    if (!cueStats) return [];
    const byScore = new Map<number, { scoreFrom: number; matches: number; nearMisses: number }>();
    for (const b of cueStats.scoreHistogram) {
      byScore.set(b.scoreFrom, { scoreFrom: b.scoreFrom, matches: b.count, nearMisses: 0 });
    }
    for (const b of cueStats.nearMissHistogram) {
      const row = byScore.get(b.scoreFrom) ?? { scoreFrom: b.scoreFrom, matches: 0, nearMisses: 0 };
      row.nearMisses = b.count;
      byScore.set(b.scoreFrom, row);
    }
    return [...byScore.values()].sort((a, b) => a.scoreFrom - b.scoreFrom);
  }, [cueStats]);

  const cueUnusedReasons = useMemo(() => {
    if (!cueStats) return [];
    return Object.entries(cueStats.unusedReasons)
      .map(([reason, count]) => ({ reason, count }))
      .sort((a, b) => b.count - a.count);
  }, [cueStats]);

  const { sortField, sortDirection: sortDir, handleSort } =
    useSortState<PodcastSortField>('totalAds', 'desc');

  const sortedPodcasts = useMemo(() => {
    if (!byPodcast?.podcasts) return [];
    return [...byPodcast.podcasts].sort((a, b) => {
      const aVal = a[sortField];
      const bVal = b[sortField];
      if (typeof aVal === 'string') return sortDir === 'asc' ? aVal.localeCompare(bVal as string) : (bVal as string).localeCompare(aVal);
      return sortDir === 'asc' ? (aVal as number) - (bVal as number) : (bVal as number) - (aVal as number);
    });
  }, [byPodcast, sortField, sortDir]);

  const topPodcasts = useMemo(() => {
    if (!byPodcast?.podcasts) return [];
    return byPodcast.podcasts.slice(0, 10);
  }, [byPodcast]);

  // Shared ledger filters (date interval, podcast, provider, model) drive both
  // the model-usage and episode-cost lists below, and all of it round-trips
  // through the URL.
  const { read, readPage, write } = useUrlParams(STATS_PARAM_DEFAULTS);
  const ledgerFrom = read('from');
  const ledgerTo = read('to');
  const ledgerPodcast = read('podcast');
  const ledgerProvider = read('provider');
  const ledgerModel = read('model');

  const modelUsagePage = readPage('muPage');
  const modelUsageSort = read('muSort') as ModelUsageSortField;
  const modelUsageDir = read('muDir') as 'asc' | 'desc';
  const episodeCostPage = readPage('ecPage');
  const episodeCostSort = read('ecSort') as EpisodeCostSortField;
  const episodeCostDir = read('ecDir') as 'asc' | 'desc';

  // Same rule as useSortState: the active column flips direction, a new one
  // resets to desc. Both reset the page, since the rows behind it change.
  const handleModelUsageSort = (field: ModelUsageSortField) => write(
    field === modelUsageSort
      ? { muDir: modelUsageDir === 'asc' ? 'desc' : 'asc', muPage: '1' }
      : { muSort: field, muDir: 'desc', muPage: '1' });
  const handleEpisodeCostSort = (field: EpisodeCostSortField) => write(
    field === episodeCostSort
      ? { ecDir: episodeCostDir === 'asc' ? 'desc' : 'asc', ecPage: '1' }
      : { ecSort: field, ecDir: 'desc', ecPage: '1' });

  const [expandedModels, toggleExpandedModel] = useExpandedKeys();
  const [expandedEpisodes, toggleExpandedEpisode] = useExpandedKeys();

  // The bare YYYY-MM-DD from <input type="date"> goes through as-is: the
  // backend reads from/to as whole days of the browser's time zone (sent as `tz`), both ends included.
  const isIntervalSpend = !!ledgerFrom || !!ledgerTo;
  const invalidSpendRange = !!ledgerFrom && !!ledgerTo && ledgerFrom > ledgerTo;
  const spendLabel = !isIntervalSpend
    ? 'Lifetime spend (all recorded runs)'
    : ledgerFrom && ledgerTo
      ? `Interval spend from ${ledgerFrom} to ${ledgerTo} (whole days, both included)`
      : ledgerFrom
        ? `Interval spend from ${ledgerFrom} onward (whole days)`
        : `Interval spend through ${ledgerTo} (whole days)`;

  const ledgerScope = useMemo(() => ({
    from: ledgerFrom || undefined,
    to: ledgerTo || undefined,
    podcastSlug: ledgerPodcast || undefined,
  }), [ledgerFrom, ledgerTo, ledgerPodcast]);

  const modelUsageParams: ModelUsageQueryParams = {
    ...ledgerScope,
    page: modelUsagePage,
    limit: LEDGER_LIMIT,
    sortBy: modelUsageSort,
    sortDir: modelUsageDir,
    provider: ledgerProvider || undefined,
    model: ledgerModel || undefined,
  };
  const systemOneParams = {
    ...ledgerScope,
    provider: ledgerProvider || undefined,
    model: ledgerModel || undefined,
  };
  const {
    data: audioMatching, isLoading: audioMatchingLoading,
    error: audioMatchingError, refetch: refetchAudioMatching,
  } = useQuery({
    queryKey: ['stats-audio-matching', ledgerScope],
    queryFn: () => getAudioMatchingStats(ledgerScope),
  });
  const {
    data: adsieveStats, isLoading: adsieveLoading,
    error: adsieveError, refetch: refetchAdsieve,
  } = useQuery({ queryKey: ['stats-adsieve'], queryFn: getAdSieveStats });
  const {
    data: sbStats, isLoading: sbLoading,
    error: sbError, refetch: refetchSb,
  } = useQuery({ queryKey: ['stats-sponsorblock'], queryFn: getSponsorBlockStats });
  const {
    data: systemOneStats, isLoading: systemOneLoading,
    error: systemOneError, refetch: refetchSystemOne,
  } = useQuery({
    queryKey: ['stats-systemone', systemOneParams],
    queryFn: () => getSystemOneStats(systemOneParams),
  });
  const {
    data: llmStats, isLoading: llmLoading,
    error: llmError, refetch: refetchLlm,
  } = useQuery({
    queryKey: ['stats-llm', systemOneParams],
    queryFn: () => getLlmStats(systemOneParams),
  });
  const llmHit = llmStats
    ? cacheHit(llmStats.tokens.cacheRead, llmStats.tokens.cacheWrite, llmStats.tokens.input)
    : { text: '' };
  const llmTokenDetails = !llmStats ? undefined : !llmStats.requests
    ? 'No recorded requests'
    : [
      llmHit.text ? `${llmHit.text} cache hit` : null,
      llmStats.tokens.cacheRead > 0 ? `${formatTokenCount(llmStats.tokens.cacheRead)} cache read` : null,
      llmStats.tokens.cacheWrite > 0 ? `${formatTokenCount(llmStats.tokens.cacheWrite)} cache write` : null,
      llmStats.tokens.reasoning > 0 ? `${formatTokenCount(llmStats.tokens.reasoning)} reasoning` : null,
      llmStats.tokens.unknownRequestCount ? `Usage unavailable for ${requestCount(llmStats.tokens.unknownRequestCount)}` : null,
    ].filter(Boolean).join(', ') || undefined;
  const cleanupStatsParams = {
    ...ledgerScope,
    provider: ledgerProvider || undefined,
    model: ledgerModel || undefined,
  };
  const {
    data: cleanupStats, isLoading: cleanupStatsLoading,
    error: cleanupStatsError, refetch: refetchCleanupStats,
  } = useQuery({
    queryKey: ['stats-cleanup', cleanupStatsParams],
    queryFn: () => getCleanupStats(cleanupStatsParams),
  });
  const {
    data: modelUsageData, isLoading: modelUsageLoading,
    error: modelUsageError, refetch: refetchModelUsage,
  } = useQuery({
    queryKey: ['stats-model-usage', modelUsageParams],
    queryFn: () => getModelUsageStats(modelUsageParams),
    // A page or sort change keeps the current rows until the next ones land.
    placeholderData: keepPreviousData,
  });

  const episodeCostParams: EpisodeCostQueryParams = {
    ...ledgerScope,
    page: episodeCostPage,
    limit: LEDGER_LIMIT,
    sortBy: episodeCostSort,
    sortDir: episodeCostDir,
    provider: ledgerProvider || undefined,
    model: ledgerModel || undefined,
  };
  const {
    data: episodeCostData, isLoading: episodeCostLoading,
    error: episodeCostError, refetch: refetchEpisodeCosts,
  } = useQuery({
    queryKey: ['stats-episode-costs', episodeCostParams],
    queryFn: () => getEpisodeCostStats(episodeCostParams),
    placeholderData: keepPreviousData,
  });

  // Complete, unpaginated option lists for the provider/model selects, so a
  // value past the first list page is still selectable.
  const {
    data: filterOptionsData, error: filterOptionsError, refetch: refetchFilterOptions,
  } = useQuery({
    queryKey: ['stats-ledger-filter-options', ledgerScope],
    queryFn: () => getLedgerFilterOptions(ledgerScope),
  });

  // A selection the current scope no longer offers is kept and marked rather
  // than dropped silently: the lists below still answer for that filter.
  const providerOptions = useMemo(
    () => withSelection(filterOptionsData?.providers ?? [], ledgerProvider),
    [filterOptionsData, ledgerProvider]
  );
  const modelOptions = useMemo(() => {
    const pairs = filterOptionsData?.pairs ?? [];
    const scoped = ledgerProvider ? pairs.filter((p) => p.provider === ledgerProvider) : pairs;
    return withSelection([...new Set(scoped.map((p) => p.model))].sort(), ledgerModel);
  }, [filterOptionsData, ledgerProvider, ledgerModel]);

  // Built from the same conditions the sections render under, so a link never
  // points at an anchor that is not on the page.
  const sectionLinks = [
    { id: 'stats-overview', label: 'Overview', show: !!dashboard },
    { id: 'stats-charts', label: 'Charts', show: topPodcasts.length > 0 || !!byDay?.days },
    { id: 'stats-reviewer', label: 'Reviewer', show: !!reviewer },
    { id: 'stats-addressing', label: 'Addressing', show: !!addressing },
    { id: 'stats-cues', label: 'Audio cues',
      show: !!cueStats && (cueStats.total > 0 || cueStats.nearMissTotal > 0) },
    { id: 'stats-spend', label: 'Spend', show: true },
    { id: 'stats-llm', label: 'LLM', show: true },
    { id: 'stats-systemone', label: 'System One', show: true },
    { id: 'stats-cleanup', label: 'Cleanup', show: true },
    { id: 'stats-audio-matching', label: 'Audio matching', show: true },
    { id: 'stats-adsieve', label: 'AdSieve', show: true },
    { id: 'stats-sponsorblock', label: 'SponsorBlock', show: true },
    { id: 'stats-podcasts', label: 'Podcasts', show: sortedPodcasts.length > 0 },
  ].filter((entry) => entry.show);

  return (
    <div>
      <div className={pageHeader}>
        <h1 className={pageTitle}>Stats</h1>
        <div className="w-full sm:w-64 min-w-0 sm:shrink-0">
        <label htmlFor="stats-summary-podcast" className={filterLabel}>Podcast</label>
        <select
          id="stats-summary-podcast"
          aria-label="Filter summary cards, charts, reviewer and addressing sections by podcast"
          value={podcastFilter}
          onChange={(e) => setPodcastFilter(e.target.value)}
          className={`${filterControl} ${selectBase}`}
        >
          <option value="">All podcasts</option>
          {feeds?.map((feed) => (
            <option key={feed.slug} value={feed.slug}>
              {feedDisplayTitle(feed)}
            </option>
          ))}
        </select>
        </div>
      </div>

      <nav aria-label="Stats sections" className={tabStrip}>
        {sectionLinks.map(({ id, label }) => (
          <a key={id} href={`#${id}`}
            className={`${tabItem} border-transparent text-muted-foreground hover:text-foreground`}>
            {label}
          </a>
        ))}
      </nav>

      <section id="stats-overview" className="scroll-mt-28">
      {/* Summary Cards */}
      {dashLoading && (
        <SkeletonStatCards count={7} lines={3} className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-4 mb-8" />
      )}
      {dashboard && (
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-4 mb-8">
          <StatTile
            label="Avg time saved"
            value={formatElapsed(dashboard.avgTimeSavedSeconds)}
            hint={<><span>Min: {formatElapsed(dashboard.minTimeSavedSeconds)}</span>{' '}<span>Max: {formatElapsed(dashboard.maxTimeSavedSeconds)}</span></>}
          />
          <StatTile
            label="Avg ads removed"
            value={dashboard.avgAdsRemoved.toFixed(1)}
            hint={<><span>Min: {String(dashboard.minAdsRemoved)}</span>{' '}<span>Max: {String(dashboard.maxAdsRemoved)}</span></>}
          />
          <StatTile
            label="Avg cost"
            value={formatCost(dashboard.avgCostPerEpisode)}
            hint={<><span>Min: {formatCost(dashboard.minCostPerEpisode)}</span>{' '}<span>Max: {formatCost(dashboard.maxCostPerEpisode)}</span></>}
          />
          <StatTile
            label="Avg processing time"
            value={formatElapsed(dashboard.avgProcessingTimeSeconds)}
            hint={<><span>Min: {formatElapsed(dashboard.minProcessingTimeSeconds)}</span>{' '}<span>Max: {formatElapsed(dashboard.maxProcessingTimeSeconds)}</span></>}
          />
          <StatTile
            label="Avg episode length"
            value={formatElapsed(dashboard.avgEpisodeLengthSeconds)}
            hint={<><span>Min: {formatElapsed(dashboard.minEpisodeLengthSeconds)}</span>{' '}<span>Max: {formatElapsed(dashboard.maxEpisodeLengthSeconds)}</span></>}
          />
          <StatTile
            label="Avg tokens per run"
            value={formatTokenCount(dashboard.avgInputTokens + dashboard.avgOutputTokens)}
            hint={<><span>In: {formatTokenCount(dashboard.avgInputTokens)}</span>{' '}<span>Out: {formatTokenCount(dashboard.avgOutputTokens)}</span></>}
          />
          <StatTile
            label="Avg audio cues"
            value={dashboard.avgAudioCuesDetected.toFixed(1)}
            hint={<><span>Min: {String(dashboard.minAudioCuesDetected)}</span>{' '}<span>Max: {String(dashboard.maxAudioCuesDetected)}</span></>}
          />
        </div>
      )}

      {/* Totals Row */}
      {dashLoading && (
        <SkeletonStatCards count={6} className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4 mb-8" />
      )}
      {dashboard && (
        <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4 mb-8">
          <StatTile label="Total episodes" value={String(dashboard.totalEpisodesProcessed)}
            hint={dashboard.totalRuns !== dashboard.totalEpisodesProcessed
              ? `${dashboard.totalRuns} processing runs` : undefined} />
          <StatTile label="Total ads removed" value={String(dashboard.totalAdsRemoved)} />
          <StatTile label="Total audio cues" value={String(dashboard.totalAudioCuesDetected)} />
          <StatTile label="Total time saved" value={formatElapsed(dashboard.totalTimeSavedSeconds)}
            hint={dashboard.episodesWithTimeSaved > 0 && dashboard.episodesWithTimeSaved !== dashboard.totalEpisodesProcessed
              ? `from ${dashboard.episodesWithTimeSaved} episodes` : undefined} />
          <StatTile label="Total cost" value={formatCost(dashboard.totalLlmCost)} />
          <StatTile label="Total tokens" value={formatTokenCount(dashboard.totalInputTokens + dashboard.totalOutputTokens)}
            hint={`In: ${formatTokenCount(dashboard.totalInputTokens)} / Out: ${formatTokenCount(dashboard.totalOutputTokens)}`} />
        </div>
      )}

      </section>

      {/* Charts */}
      <div id="stats-charts" className="scroll-mt-28 grid grid-cols-1 lg:grid-cols-2 gap-6 mb-8">
        {/* Top Podcasts by Ads */}
        {podLoading && <SkeletonChart />}
        {topPodcasts.length > 0 && (
          <div className="bg-card rounded-lg border border-border p-4">
            <h2 className={`${cardTitle} mb-4`}>Top podcasts by ads removed</h2>
            <ResponsiveContainer width="100%" height={300}>
              <BarChart data={topPodcasts} layout="vertical" margin={{ left: 4, right: 12 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={theme.border} />
                <XAxis type="number" tick={{ fill: theme.foreground, fontSize: 12 }} />
                <YAxis
                  dataKey="podcastTitle"
                  type="category"
                  width={116}
                  tick={{ fill: theme.foreground, fontSize: 12 }}
                  tickFormatter={(v: string) => v.length > podcastLabelMax + 1 ? v.slice(0, podcastLabelMax) + '..' : v}
                />
                <Tooltip {...tooltipStyle} />
                <Bar dataKey="totalAds" name="Total Ads" radius={[0, 4, 4, 0]}>
                  {topPodcasts.map((_, i) => {
                    const lead = i === 0;
                    return <Cell key={i} fill={lead ? theme.primary : theme.foreground} fillOpacity={lead ? 0.85 : 0.3} />;
                  })}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}

        {/* Episodes by Day of Week */}
        {dayLoading && <SkeletonChart />}
        {weekDays && (
          <div className="bg-card rounded-lg border border-border p-4">
            <h2 className={`${cardTitle} mb-4`}>Episodes processed by day</h2>
            <ResponsiveContainer width="100%" height={300}>
              <BarChart data={weekDays} margin={{ left: 0, right: 20 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={theme.border} />
                <XAxis
                  dataKey="day"
                  tick={{ fill: theme.foreground, fontSize: 12 }}
                  tickFormatter={(v: string) => v.slice(0, 3)}
                />
                <YAxis tick={{ fill: theme.foreground, fontSize: 12 }} />
                <Tooltip {...tooltipStyle} />
                <Bar dataKey="count" name="Episodes" fill={theme.primary} fillOpacity={0.85} radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      {/* Ad reviewer stats. Renders whenever the query has loaded; all-zero
          counts are the visible signal that the reviewer is configured but
          has not yet run on any episode. */}
      {reviewer && (
        <div id="stats-reviewer" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
          <h2 className={`${cardTitle} mb-4`}>Ad reviewer stats</h2>
          {reviewer.totalReviews === 0 && (
            <p className="text-sm text-muted-foreground mb-4">
              {llmEnabled
                ? 'No reviews yet. Enable ad reviewer in Settings, AI and processing section, then reprocess an episode.'
                : `No reviews. ${LLM_DISABLED_REASON}`}
            </p>
          )}
          <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
            <StatTile label="Total reviews" value={reviewer.totalReviews} />
            <StatTile label="Confirmed" value={reviewer.verdictCounts.confirmed} />
            <StatTile label="Adjusted" value={reviewer.verdictCounts.adjust} />
            <StatTile label="Rejected" value={reviewer.verdictCounts.reject} />
            <StatTile label="Resurrected" value={reviewer.verdictCounts.resurrect} />
            <StatTile label="Failed" value={reviewer.verdictCounts.failure} />
            <StatTile label="Abstained" value={reviewer.verdictCounts.inconclusive} />
            <StatTile label="Pass 1 adjusts" value={reviewer.pass1AdjustmentCount} />
            <StatTile label="Pass 2 adjusts" value={reviewer.pass2AdjustmentCount} />
            <StatTile label="Avg shift" value={`${reviewer.avgBoundaryShiftSeconds}s`} />
          </div>
        </div>
      )}

      {/* Addressing modes. Renders whenever the query has loaded; all-zero
          counts are the visible signal that neither mode has run yet. */}
      {addressing && (
        <div id="stats-addressing" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
          <h2 className={`${cardTitle} mb-1`}>Addressing modes</h2>
          <p className="text-sm text-muted-foreground mb-4">
            Contract compliance and ad yield per addressing mode. Random-mode runs count toward whichever mode was drawn. Yield is recorded from 2.92.0 on, so its sample can lag the compliance sample.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            {(['timestamps', 'segment_ids'] as const).map((mode) => {
              const stats = addressing.modes[mode];
              return (
                <div key={mode} className="bg-secondary/50 rounded-md p-4">
                  <p className="text-sm font-semibold text-foreground mb-3">
                    {mode === 'timestamps' ? 'Timestamps' : 'Segment IDs'}
                  </p>
                  <div className="grid grid-cols-3 gap-3">
                    <Metric label="Runs" value={stats.runs} />
                    <Metric label="Windows judged" value={stats.windowsJudged} />
                    <Metric label="Compliance" value={`${stats.compliancePct.toFixed(1)}%`} />
                  </div>
                  <div className="mt-3 pt-3 border-t border-border">
                    {stats.yieldRuns > 0 ? (
                      <>
                        <div className="grid grid-cols-3 gap-3">
                          <Metric label="Ads kept" value={`${stats.adsKept} / ${stats.adsProposed}`} />
                          <Metric label="Kept rate" value={`${stats.keptPct.toFixed(1)}%`} />
                          <Metric label="Yield runs" value={stats.yieldRuns} />
                        </div>
                        {(stats.adsDroppedInvalidRef > 0 || stats.adsDroppedOutOfWindow > 0 || stats.adsDroppedTooLong > 0) && (
                          <p className="text-xs text-muted-foreground mt-2">
                            Dropped: {stats.adsDroppedInvalidRef} invalid ref, {stats.adsDroppedOutOfWindow} out of window, {stats.adsDroppedTooLong} too long
                          </p>
                        )}
                      </>
                    ) : (
                      <p className="text-xs text-muted-foreground">No yield data yet</p>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Audio cue telemetry. Renders once the aggregate query loads and there
          is any recorded cue (matches or near-misses). Below-threshold
          near-misses show as a distinct series; they never affected cuts. */}
      {cueStats && (cueStats.total > 0 || cueStats.nearMissTotal > 0) && (
        <div id="stats-cues" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
          <h2 className={`${cardTitle} mb-4`}>Audio cue telemetry</h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mb-6">
            <StatTile label="Matches" value={cueStats.total} />
            <StatTile label="Snapped" value={cueStats.snapped} />
            <StatTile label="Paired" value={cueStats.paired} />
            <StatTile label="Near-misses" value={cueStats.nearMissTotal} />
          </div>
          {cueHistogram.length > 0 && (
            <>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground mb-2">
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-2.5 h-2.5 rounded-xs bg-primary/85 shrink-0" aria-hidden="true" />
                  Matches (affected cuts)
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-2.5 h-2.5 rounded-xs shrink-0" style={{ backgroundColor: NEAR_MISS_COLOR, opacity: NEAR_MISS_OPACITY }} aria-hidden="true" />
                  Near-misses (never affected cuts)
                </span>
              </div>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={cueHistogram} margin={{ left: 0, right: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={theme.border} />
                  <XAxis
                    dataKey="scoreFrom"
                    tick={{ fill: theme.foreground, fontSize: 12 }}
                  />
                  <YAxis tick={{ fill: theme.foreground, fontSize: 12 }} />
                  <Tooltip {...tooltipStyle} />
                  <Bar dataKey="matches" name="Matches (affected cuts)"
                       fill={theme.primary} fillOpacity={0.85} radius={[4, 4, 0, 0]} />
                  <Bar dataKey="nearMisses" name="Near-misses (never affected cuts)"
                       fill={NEAR_MISS_COLOR} fillOpacity={NEAR_MISS_OPACITY} radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </>
          )}
          {cueUnusedReasons.length > 0 && (
            <div className="mt-6">
              <h3 className="text-sm font-medium text-muted-foreground mb-2">
                Unused cue reasons
              </h3>
              <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
                {cueUnusedReasons.map(({ reason, count }) => (
                  <StatTile key={reason} label={reason.replace(/_/g, ' ')} value={count} />
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* LLM cost ledger: provider/model usage and per-episode spend, both
          paginated and sorted server-side over the llm_call_usage ledger.
          Includes failed and cancelled runs that incurred cost. */}
      <div id="stats-spend" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>Spend</h2>
        <p className="text-sm text-muted-foreground mb-4">
          Spend by provider, model, and episode across LLM and System One calls, including failed or cancelled runs that incurred cost.
          The filters below apply to spend, LLM calls, System One calls, and pattern cleanup activity. Dates select whole days in your browser's time zone.
        </p>

        <div className={`${filterGrid} lg:grid-cols-5 mb-3`}>
          <div className="grid grid-cols-2 gap-2 sm:gap-4 min-w-0 min-[375px]:col-span-2">
          <DateField
            id="spendFrom"
            label="From"
            value={ledgerFrom}
            max={ledgerTo || undefined}
            onChange={(value) => write({ from: value, muPage: '1', ecPage: '1' })}
          />
          <DateField
            id="spendTo"
            label="To"
            value={ledgerTo}
            min={ledgerFrom || undefined}
            onChange={(value) => write({ to: value, muPage: '1', ecPage: '1' })}
          />
          </div>
          <div className="min-w-0">
          <label htmlFor="spendPodcast" className={filterLabel}>Podcast</label>
          <select
            id="spendPodcast"
            aria-label="Filter spend by podcast"
            value={ledgerPodcast}
            onChange={(e) => write({ podcast: e.target.value, muPage: '1', ecPage: '1' })}
            className={`${filterControl} ${selectBase}`}
          >
            <option value="">All podcasts</option>
            {feeds?.map((feed) => (
              <option key={feed.slug} value={feed.slug}>
                {feedDisplayTitle(feed)}
              </option>
            ))}
          </select>
          </div>
          <div className="min-w-0">
          <label htmlFor="spendProvider" className={filterLabel}>Provider</label>
          <select
            id="spendProvider"
            aria-label="Filter spend by provider"
            value={ledgerProvider}
            onChange={(e) => write({ provider: e.target.value, model: '', muPage: '1', ecPage: '1' })}
            className={`${filterControl} ${selectBase}`}
          >
            <option value="">All providers</option>
            {providerOptions.map(({ value, inScope }) => (
              <option key={value} value={value}>
                {inScope ? value : `${value} (no data in range)`}
              </option>
            ))}
          </select>
          </div>
          <div className="min-w-0">
          <label htmlFor="spendModel" className={filterLabel}>Model</label>
          <select
            id="spendModel"
            aria-label="Filter spend by model"
            value={ledgerModel}
            onChange={(e) => write({ model: e.target.value, muPage: '1', ecPage: '1' })}
            className={`${filterControl} ${selectBase}`}
          >
            <option value="">All models</option>
            {modelOptions.map(({ value, inScope }) => (
              <option key={value} value={value}>
                {inScope ? value : `${value} (no data in range)`}
              </option>
            ))}
          </select>
          </div>
        </div>
        {invalidSpendRange && <p role="alert" className="mb-3 text-sm text-destructive">From date must be on or before To date.</p>}
        <p className="text-sm text-muted-foreground mb-6">{spendLabel}</p>

        {filterOptionsError && (
          <QueryErrorPanel
            message={`Could not load the provider and model filter options: ${getErrorMessage(filterOptionsError)}. The lists below may not offer every value.`}
            onRetry={() => { void refetchFilterOptions(); }}
          />
        )}

        <h3 className={`${cardTitle} mb-3`}>Provider and model usage</h3>
        {modelUsageLoading && <SkeletonRows count={5} />}
        {modelUsageError && (
          <QueryErrorPanel
            message={`Could not load provider and model usage: ${getErrorMessage(modelUsageError)}. This is a failed request, not an absence of spend.`}
            onRetry={() => { void refetchModelUsage(); }}
          />
        )}
        {modelUsageData && (
          <>
            <ModelUsageTable
              items={modelUsageData.items}
              sortField={modelUsageSort}
              sortDir={modelUsageDir}
              onSort={handleModelUsageSort}
              expanded={expandedModels}
              onToggle={toggleExpandedModel}
            />
            <Pagination
              page={modelUsagePage}
              totalPages={modelUsageData.totalPages}
              total={modelUsageData.total}
              onPage={(p) => write({ muPage: String(p) })}
            />
          </>
        )}

        <h3 className={`${cardTitle} mb-3 mt-8`}>Episode costs</h3>
        {episodeCostLoading && <SkeletonRows count={5} />}
        {episodeCostError && (
          <QueryErrorPanel
            message={`Could not load episode costs: ${getErrorMessage(episodeCostError)}. This is a failed request, not an absence of spend.`}
            onRetry={() => { void refetchEpisodeCosts(); }}
          />
        )}
        {episodeCostData && (
          <>
            <EpisodeCostTable
              items={episodeCostData.items}
              sortField={episodeCostSort}
              sortDir={episodeCostDir}
              onSort={handleEpisodeCostSort}
              expanded={expandedEpisodes}
              onToggle={toggleExpandedEpisode}
            />
            <Pagination
              page={episodeCostPage}
              totalPages={episodeCostData.totalPages}
              total={episodeCostData.total}
              onPage={(p) => write({ ecPage: String(p) })}
            />
          </>
        )}
      </div>

      <div id="stats-llm" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>LLM calls</h2>
        <p className="text-sm text-muted-foreground mb-3">
          Uses the Spend filters above. One call may send several requests.
        </p>
        {llmLoading && <SkeletonRows count={2} />}
        {llmError && (
          <QueryErrorPanel
            message={`Could not load LLM call stats: ${getErrorMessage(llmError)}.`}
            onRetry={() => { void refetchLlm(); }}
            retryLabel="Retry LLM stats"
          />
        )}
        {llmStats && (
          llmStats.calls === 0 ? (
            <p className="text-sm text-muted-foreground">No LLM calls match these filters.</p>
          ) : (
            <div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <StatTile label="Calls" value={String(llmStats.calls)} />
                <StatTile label="HTTP requests" value={String(llmStats.requests)} />
                <StatTile label="Success / failed / inconclusive" value={`${llmStats.outcomes.success} / ${llmStats.outcomes.failure} / ${llmStats.outcomes.inconclusive}`} hint={llmStats.outcomes.inFlight > 0 ? `${llmStats.outcomes.inFlight} in flight` : undefined} />
                <StatTile label="Average call time" value={formatMs(llmStats.callLatencyMsAverage)} />
                <StatTile label="Average request time" value={formatMs(llmStats.dispatchLatencyMsAverage)} hint="Per HTTP request" />
                <StatTile label="Token usage" value={`${formatTokenCount(llmStats.tokens.input)} in / ${formatTokenCount(llmStats.tokens.output)} out`} hint={llmTokenDetails} />
                <StatTile label="Known cost" value={formatKnownCallCost(llmStats.costUsd)} hint={!llmStats.requests ? 'No recorded requests' : llmStats.unknownCostRequestCount ? `${requestCount(llmStats.unknownCostRequestCount)} unpriced` : undefined} />
              </div>
              {Object.keys(llmStats.byPhase).length > 0 && (
                <div className="mt-4 border-t border-border pt-3">
                  <h4 className="text-sm font-semibold text-foreground mb-2">Calls by phase</h4>
                  <div className={`max-w-md ${tableCard}`}>
                  <table aria-label="Calls by phase" className="w-full">
                    <thead className={tableHead}>
                      <tr>
                        <th scope="col" className={th}>Phase</th>
                        <th scope="col" className={thRight}>Calls</th>
                        <th scope="col" className={thRight}>Cost</th>
                      </tr>
                    </thead>
                    <tbody className={tableBody}>
                      {Object.entries(llmStats.byPhase).sort(([, x], [, y]) => y.calls - x.calls).map(([phase, entry]) => (
                        <tr key={phase} className={tableRow}>
                          <td className={`${td} text-foreground`}>{phase}</td>
                          <td className={tdNum}>{entry.calls}</td>
                          <td className={tdNum}>{formatKnownCallCost(entry.costUsd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  </div>
                </div>
              )}
            </div>
          )
        )}
      </div>

      <div id="stats-systemone" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>System One calls</h2>
        <p className="text-sm text-muted-foreground mb-3">
          Uses the Spend filters above. One call may send several requests.
        </p>
        {systemOneLoading && <SkeletonRows count={2} />}
        {systemOneError && (
          <QueryErrorPanel
            message={`Could not load System One call stats: ${getErrorMessage(systemOneError)}.`}
            onRetry={() => { void refetchSystemOne(); }}
            retryLabel="Retry System One stats"
          />
        )}
        {systemOneStats && (
          systemOneStats.calls === 0 ? (
            <p className="text-sm text-muted-foreground">No System One calls match these filters.</p>
          ) : (
            <div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <StatTile label="Calls" value={String(systemOneStats.calls)} />
                <StatTile label="HTTP requests" value={String(systemOneStats.requests)} />
                <StatTile label="Completed / failed / inconclusive" value={`${systemOneStats.outcomes.completed} / ${systemOneStats.outcomes.failed} / ${systemOneStats.outcomes.inconclusive}`} />
                <StatTile label="Average call time" value={formatMs(systemOneStats.logicalLatencyMsAverage)} />
                <StatTile label="Token usage" value={`${formatTokenCount(systemOneStats.tokens.input)} in / ${formatTokenCount(systemOneStats.tokens.output)} out`} hint={!systemOneStats.requests ? 'No recorded requests' : systemOneStats.tokens.unknownRequestCount ? `Usage unavailable for ${requestCount(systemOneStats.tokens.unknownRequestCount)}` : undefined} />
                <StatTile label="Known cost" value={formatKnownCallCost(systemOneStats.costUsd)} hint={!systemOneStats.requests ? 'No recorded requests' : systemOneStats.unknownCostRequestCount ? `${requestCount(systemOneStats.unknownCostRequestCount)} unpriced` : undefined} />
                <StatTile label="Average request time" value={formatMs(systemOneStats.dispatchLatencyMsAverage)} hint="Per HTTP request" />
              </div>
              {Object.keys(systemOneStats.reviewReasons).length > 0 && (
                <div className="mt-4 border-t border-border pt-3">
                  <h4 className="text-sm font-semibold text-foreground mb-2">Review outcomes by reason</h4>
                  <ul className="flex flex-wrap gap-x-4 gap-y-2 text-sm text-muted-foreground">
                    {Object.entries(systemOneStats.reviewReasons).map(([reason, count]) => (
                      <li key={reason}>{reason}: <span className="tabular-nums text-foreground">{count}</span></li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )
        )}
      </div>

      <div id="stats-cleanup" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>Pattern cleanup activity</h2>
        <p className="text-sm text-muted-foreground mb-3">
          Uses the Spend filters above.
        </p>
        {cleanupStatsLoading && <SkeletonRows count={2} />}
        {cleanupStatsError && (
          <QueryErrorPanel
            message={`Could not load pattern cleanup stats: ${getErrorMessage(cleanupStatsError)}.`}
            onRetry={() => { void refetchCleanupStats(); }}
            retryLabel="Retry pattern cleanup stats"
          />
        )}
        {cleanupStats && (
          <div>
            <h4 className="text-sm font-semibold text-foreground mb-3">Runs</h4>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <StatTile label="Total runs" value={String(cleanupStats.runs.total)} />
              <StatTile label="Running / completed / failed" value={`${cleanupStats.runs.running} / ${cleanupStats.runs.completed} / ${cleanupStats.runs.failed}`} />
              <StatTile label="Exact / legacy runs" value={`${cleanupStats.runs.exactAccounting} / ${cleanupStats.runs.legacy}`} />
              <StatTile label="Runs with unknown spend" value={String(cleanupStats.coverage.historicalRunCountWithUnknownSpend)} />
            </div>

            <h4 className="text-sm font-semibold text-foreground mt-5 mb-3">Patterns</h4>
            <div className="grid grid-cols-2 gap-3">
              <StatTile label="Tracked pattern checks" value={String(cleanupStats.patterns.checked)} hint={`${cleanupStats.patterns.distinctChecked} distinct patterns`} />
              <StatTile label="Tracked model reviews" value={String(cleanupStats.patterns.modelReviewed)} />
              <StatTile label="Patterns with suggestions / changed" value={`${cleanupStats.patterns.proposed} / ${cleanupStats.patterns.changed}`} />
              <StatTile label="Legacy reported reviews" value={String(cleanupStats.patterns.legacyReportedReviews)} hint="Older run records without exact check history" />
            </div>

            <div className="mt-5">
              <h4 className="text-sm font-semibold text-foreground mb-2">Suggested and applied actions</h4>
              <p className="text-xs text-muted-foreground mb-2">Counts by action type. Accepted includes reverted actions.</p>
              <div className={`hidden sm:block ${tableCard}`}>
                <div role="region" aria-label="Cleanup actions table; scroll for more columns" tabIndex={0} className="overflow-x-auto">
                  <table aria-label="Cleanup actions" className="w-full">
                    <thead className={tableHead}>
                      <tr>
                        <th scope="col" className={th}>Action</th>
                        <th scope="col" className={thRight}>Proposed</th>
                        <th scope="col" className={thRight}>Accepted</th>
                        <th scope="col" className={thRight}>Applied</th>
                        <th scope="col" className={thRight}>Reverted</th>
                      </tr>
                    </thead>
                    <tbody className={tableBody}>{Object.entries(cleanupStats.actions).map(([action, counts]) => (
                      <tr key={action} className={tableRow}>
                        <th scope="row" className={`${td} text-left font-normal text-foreground`}>{CLEANUP_ACTION_LABELS[action] ?? action}</th>
                        <td className={tdNum}>{counts.proposed}</td>
                        <td className={tdNum}>{counts.accepted}</td>
                        <td className={tdNum}>{counts.applied}</td>
                        <td className={tdNum}>{counts.reverted}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              </div>
              <div className="sm:hidden space-y-3">
                {Object.entries(cleanupStats.actions).map(([action, counts]) => (
                  <div key={action} className="rounded-lg border border-border bg-muted/40 p-3">
                    <h5 className="text-sm font-semibold text-foreground mb-2">{CLEANUP_ACTION_LABELS[action] ?? action}</h5>
                    <dl className="text-sm space-y-1">
                      {(['proposed', 'accepted', 'applied', 'reverted'] as const).map((kind) => (
                        <div key={kind} className="flex justify-between gap-2">
                          <dt className="text-muted-foreground">{kind[0].toUpperCase() + kind.slice(1)}</dt>
                          <dd className="text-foreground tabular-nums">{counts[kind]}</dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                ))}
              </div>
            </div>

            <CleanupUsageCards title="Cleanup request usage" usage={cleanupStats.usage} />
            {cleanupStats.unattributedUsage && (
              <CleanupUsageCards title="Unattributed cleanup requests" usage={cleanupStats.unattributedUsage} />
            )}
            <p className="mt-4 text-xs text-muted-foreground">
              {cleanupStats.coverage.proposalHistoryCompleteSince
                ? `Exact check history is unavailable. Proposal history is complete since ${cleanupStats.coverage.proposalHistoryCompleteSince}.`
                : 'Exact historical check and proposal history is unavailable.'}
              {' '}{ledgerPodcast
                ? 'Older unlinked suggestions are excluded from this feed; historical attribution is unavailable.'
                : `Historical feed attribution is unavailable for ${cleanupStats.coverage.unattributedProposalCount} proposals.`}
              {' '}Global and network pattern costs are not allocated to feeds.
            </p>
          </div>
        )}

      </div>

      <div id="stats-audio-matching" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>Audio matching</h2>
        <p className="text-sm text-muted-foreground mb-3">
          Uses the date range and podcast filter above. Counts audio fingerprint matches in that period.
        </p>
        <StatTilesState what="audio matching stats" loading={audioMatchingLoading} error={audioMatchingError}
          onRetry={() => { void refetchAudioMatching(); }} tiles={4} grid="grid grid-cols-2 sm:grid-cols-4 gap-3" />
        {audioMatching && (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <StatTile label="Patterns with audio" value={audioMatching.patternsWithAudio} hint={`of ${audioMatching.patternsTotal}`} />
            <StatTile label="Audio matches" value={audioMatching.audioMatches} />
            <StatTile label="Found by audio only" value={audioMatching.foundByAudioOnly} />
            <StatTile label="Not this ad" value={audioMatching.notThisAd} />
          </div>
        )}
        {audioMatching?.historyBackfillPending && (
          <p className="text-sm text-muted-foreground mt-3">
            {IS_DEMO ? 'Match history does not update in this demo.' : 'Match history is still being filled in.'}
          </p>
        )}
      </div>

      <div id="stats-adsieve" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>AdSieve (Beta)</h2>
        <p className="text-sm text-muted-foreground mb-4">
          What AdSieve patterns did on this instance. These numbers ignore the filters above.
        </p>
        <StatTilesState what="AdSieve stats" loading={adsieveLoading} error={adsieveError}
          onRetry={() => { void refetchAdsieve(); }} tiles={3} grid="grid grid-cols-2 lg:grid-cols-3 gap-3 [&>*:last-child]:max-lg:col-span-2" />
        {adsieveStats && !adsieveError && <AdSieveStatsPanel stats={adsieveStats} />}
      </div>

      <div id="stats-sponsorblock" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
        <h2 className={`${cardTitle} mb-1`}>SponsorBlock</h2>
        <p className="text-sm text-muted-foreground mb-4">
          What SponsorBlock marks did on this instance. These numbers ignore the filters above.
        </p>
        <StatTilesState what="SponsorBlock stats" loading={sbLoading} error={sbError}
          onRetry={() => { void refetchSb(); }} tiles={3} grid="grid grid-cols-2 lg:grid-cols-3 gap-3 [&>*:last-child]:max-lg:col-span-2" />
        {sbStats && !sbError && <SponsorBlockStatsPanel stats={sbStats} />}
      </div>

      {/* Podcast Stats Table */}
      <div id="stats-podcasts" className="scroll-mt-28" />
      {/* Mobile and Tablet Card Layout */}
      {sortedPodcasts.length > 0 && (
        <div className="lg:hidden space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className={cardTitle}>All podcasts</h2>
            <div className="flex items-center gap-2 w-full sm:w-auto">
              <span className="text-sm text-muted-foreground shrink-0">Sort by</span>
              <select
                aria-label="Sort podcasts by"
                value={sortField}
                onChange={(e) => handleSort(e.target.value as PodcastSortField)}
                className={`flex-1 min-w-0 sm:flex-none ${selectBase}`}
              >
                <option value="podcastTitle">Podcast</option>
                <option value="episodeCount">Episodes</option>
                <option value="runCount">Runs</option>
                <option value="totalAds">Total ads</option>
                <option value="avgAds">Avg ads</option>
                <option value="avgTimeSavedSeconds">Avg time saved</option>
                <option value="avgEpisodeLengthSeconds">Avg length</option>
                <option value="totalCost">Total cost</option>
                <option value="avgTokensPerEpisode">Avg tokens per run</option>
              </select>
              <SortDirButton sortDir={sortDir} onClick={() => handleSort(sortField)} noun="podcasts" />
            </div>
          </div>
          <div className={cardGrid}>
            {sortedPodcasts.map((p) => (
              <div key={p.podcastSlug} className={rowCard}>
                <Link to={`/feeds/${p.podcastSlug}`} className={`${tableLink} text-sm font-semibold block mb-2 truncate`} title={p.podcastTitle}>
                  {p.podcastTitle}
                </Link>
                <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                  <span className="text-muted-foreground">Episodes</span>
                  <span className="text-foreground text-right tabular-nums">{p.episodeCount}</span>
                  <span className="text-muted-foreground">Runs</span>
                  <span className="text-foreground text-right tabular-nums">{p.runCount}</span>
                  <span className="text-muted-foreground">Total ads</span>
                  <span className="text-foreground text-right tabular-nums">{p.totalAds}</span>
                  <span className="text-muted-foreground">Avg ads</span>
                  <span className="text-foreground text-right tabular-nums">{p.avgAds}</span>
                  <span className="text-muted-foreground">Avg time saved</span>
                  <span className="text-foreground text-right tabular-nums">{formatElapsed(p.avgTimeSavedSeconds)}</span>
                  <span className="text-muted-foreground">Avg length</span>
                  <span className="text-foreground text-right tabular-nums">{formatElapsed(p.avgEpisodeLengthSeconds)}</span>
                  <span className="text-muted-foreground">Total cost</span>
                  <span className="text-foreground text-right tabular-nums">{formatCost(p.totalCost)}</span>
                  <span className="text-muted-foreground">Tokens (In/Out)</span>
                  <span className="text-foreground text-right tabular-nums">{formatTokenCount(p.totalInputTokens)} / {formatTokenCount(p.totalOutputTokens)}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Desktop Table Layout */}
      {sortedPodcasts.length > 0 && (
        <div className={`hidden lg:block ${tableCard}`}>
          <h2 className={`${cardTitle} p-4 pb-2`}>All podcasts</h2>
          <div role="region" aria-label="Statistics table; scroll for more columns" tabIndex={0} className="overflow-x-auto">
            <table aria-label="Podcast totals" className="w-full">
              <thead className={tableHead}>
                <tr>
                  <SortHeader field="podcastTitle" label="Podcast" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="episodeCount" label="Episodes" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="runCount" label="Runs" className="px-4 hidden lg:table-cell" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="totalAds" label="Total ads" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="avgAds" label="Avg ads" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="avgTimeSavedSeconds" label="Avg time saved" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="avgEpisodeLengthSeconds" label="Avg length" className="px-4 hidden lg:table-cell" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="totalCost" label="Total cost" className="px-4 hidden lg:table-cell" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                  <SortHeader field="avgTokensPerEpisode" label="Avg tokens per run" className="px-4 hidden lg:table-cell" align="right" sortField={sortField} sortDirection={sortDir} onSort={handleSort} />
                </tr>
              </thead>
              <tbody className={tableBody}>
                {sortedPodcasts.map((p) => (
                  <tr key={p.podcastSlug} className={tableRow}>
                    <td className={td}>
                      <Link to={`/feeds/${p.podcastSlug}`} className={`${tableLink} text-sm truncate max-w-[200px] block`} title={p.podcastTitle}>{p.podcastTitle}</Link>
                    </td>
                    <td className={tdNum}>{p.episodeCount}</td>
                    <td className={`${tdNum} hidden lg:table-cell`}>{p.runCount}</td>
                    <td className={tdNum}>{p.totalAds}</td>
                    <td className={tdNum}>{p.avgAds}</td>
                    <td className={tdNum}>{formatElapsed(p.avgTimeSavedSeconds)}</td>
                    <td className={`${tdNum} hidden lg:table-cell`}>{formatElapsed(p.avgEpisodeLengthSeconds)}</td>
                    <td className={`${tdNum} hidden lg:table-cell`}>{formatCost(p.totalCost)}</td>
                    <td className={`${tdNum} hidden lg:table-cell`}>
                      <span>{formatTokenCount(p.avgTokensPerEpisode)}</span>
                      <span className="text-xs text-muted-foreground ml-1">({formatTokenCount(p.totalInputTokens)}/{formatTokenCount(p.totalOutputTokens)})</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

function CleanupUsageCards({ title, usage }: { title: string; usage: CleanupStatsUsage }) {
  return (
    <>
      <h4 className="text-sm font-semibold text-foreground mt-5 mb-3">{title}</h4>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <StatTile label="HTTP requests" value={String(usage.requests)} />
        <StatTile label="Token usage" value={`${formatTokenCount(usage.inputTokens)} in / ${formatTokenCount(usage.outputTokens)} out`} hint={!usage.requests ? 'No recorded requests' : usage.unknownUsageRequestCount ? `Usage unavailable for ${usage.unknownUsageRequestCount} requests` : undefined} />
        <StatTile label="Known cost" value={formatKnownCallCost(usage.knownCostUsd)} hint={!usage.requests ? 'No recorded requests' : usage.unknownCostRequestCount ? `${usage.unknownCostRequestCount} requests unpriced` : undefined} />
        <StatTile label="Unknown usage / cost requests" value={`${usage.unknownUsageRequestCount} / ${usage.unknownCostRequestCount}`} />
      </div>
    </>
  );
}

function formatKnownCallCost(amount: string): string {
  const value = Number(amount);
  return value > 0 && formatCost(value) === '$0.0000' ? '<$0.0001' : formatCost(value);
}
