import { useState, useEffect, useMemo, useRef } from 'react';
import PageTabs from '../components/PageTabs';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';
import { useUrlParams, useUrlSearch, useUrlSort } from '../hooks/useUrlParams';
import {
  getPatterns, getPattern, getPatternStats, AdPattern, updatePattern,
  protectPattern, unprotectPattern, PATTERN_SOURCE_COMMUNITY,
} from '../api/patterns';
import {
  triggerCommunitySync, getCommunitySyncStatus,
} from '../api/community';
import PatternDetailModal from '../components/PatternDetailModal';
import PatternMergeSuggestions from '../components/PatternMergeSuggestions';
import { SkeletonRows } from '../components/Skeleton';
import { Pagination } from '../components/Pagination';
import { tableBody, tableCard, tableHead, tableRow, tableLink, tdEmpty, thCompact, padCompact, tdCompact, tdCompactNum, rowCard, cardGrid } from '../components/tableStyles';
import { SortHeader } from '../components/SortHeader';
import SortControls from '../components/SortControls';
import { ScopeBadge } from '../components/ScopeBadge';
import { CommunityBadge } from '../components/CommunityBadge';
import { PatternTrustBadge } from '../components/PatternTrustBadge';
import { Badge } from '../components/Badge';
import { SegmentCategoryBadge } from '../components/SegmentCategoryBadge';
import { PatternImportDialog } from '../components/PatternImportDialog';
import { PatternExportDialog } from '../components/PatternExportDialog';
import { formatDateShort, formatDateTime } from '../utils/format';
import { audioSummaryLabel } from '../utils/patternAudio';
import {
  SEGMENT_CATEGORY_FILTER_OPTIONS, UNSET_CATEGORY,
} from '../utils/segmentCategory';
import AdReviewTab from './patterns/AdReviewTab';
import DetectedAdsTab from './patterns/DetectedAdsTab';
import CleanupTab from './patterns/CleanupTab';
import { SponsorsSection } from './SponsorsPage';
import { getPatternCleanupStatus, patternCleanupQueryKey } from '../api/patternCleanup';
import UnresolvedCorrectionsPanel from './patterns/UnresolvedCorrectionsPanel';
import { RefreshCw } from 'lucide-react';
import StatTile from '../components/StatTile';
import Checkbox from '../components/Checkbox';
import {
  SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, type SegmentCategory,
} from '../utils/segmentCategory';
import { ActiveBadge } from '../components/ActiveBadge';
import { btnBase, btnOutline } from '../components/buttonStyles';
import { focusRing, inputBase, selectBase, filterGrid, filterLabel, filterControl } from '../components/fieldStyles';
import { countPill, tint } from '../components/badgeStyles';
import { pageHeader, pageTitle } from '../components/pageStyles';
import { tableActionBtn } from '../components/rowActionStyles';
import { DemoDisabled } from '../components/DemoDisabled';
import { Link } from 'react-router';

type ScopeFilter = 'all' | 'global' | 'network' | 'platform' | 'podcast';
type OriginFilter = 'all' | 'auto' | 'user';
type SourceFilter = 'all' | 'local' | 'community' | 'imported';
type PatternsTab = 'patterns' | 'ad-review' | 'detected-ads' | 'cleanup' | 'sponsors';
const OTHER_TABS: readonly string[] = ['ad-review', 'detected-ads', 'cleanup', 'sponsors'];
const SORT_FIELDS: readonly (keyof AdPattern)[] = [
  'id', 'scope', 'sponsor', 'confirmation_count', 'false_positive_count', 'created_at', 'last_matched_at',
];
const SCOPE_LABELS: Record<ScopeFilter, string> = {
  all: 'All', global: 'Global', network: 'Network', platform: 'Ad platform', podcast: 'Podcast',
};
const SCOPE_FILTERS = Object.keys(SCOPE_LABELS) as ScopeFilter[];
const ORIGIN_FILTERS: readonly OriginFilter[] = ['all', 'auto', 'user'];
type AudioFilter = 'all' | 'has' | 'on' | 'off' | 'none';
const AUDIO_FILTERS: readonly AudioFilter[] = ['all', 'has', 'on', 'off', 'none'];
const SOURCE_FILTERS: readonly SourceFilter[] = ['all', 'local', 'community', 'imported'];

// Page, filters, search and sort live in the URL so Back and reload return to the same place.
const PATTERN_PARAM_DEFAULTS = {
  page: '1', scope: 'all', origin: 'all', source: 'all', audio: 'all', category: '', inactive: '',
};

// Column widths in px, Sponsor (index 2) unsized so it takes the spare width. Sortable headers
// leave room for label, sort arrow and padding; the table's min-w is these plus about 108px for Sponsor.
const COLUMN_WIDTHS = ['w-[66px]', 'w-[124px]', '', 'w-[148px]', 'w-[108px]', 'w-[116px]', 'w-[116px]', 'w-[108px]', 'w-[136px]', 'w-[84px]', 'w-[96px]'];

// Short date with the full date and time as its tooltip, `-` when missing.
function ShortDate({ value }: { value: string | null }) {
  return <span title={value ? formatDateTime(value) : undefined}>{formatDateShort(value)}</span>;
}

const hasExtraBadges = (p: AdPattern) => p.created_by === 'user' || p.source === PATTERN_SOURCE_COMMUNITY;
// An unprotected synced pattern is left out of matching while the community kill switch is off.
const isSwitchedOff = (p: AdPattern, matchingOff: boolean) =>
  matchingOff && p.source === PATTERN_SOURCE_COMMUNITY && !p.protected_from_sync;

function PatternsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get('tab');
  const activeTab: PatternsTab =
    tabParam && OTHER_TABS.includes(tabParam) ? (tabParam as PatternsTab) : 'patterns';
  const { read, readOneOf, readPage, write } = useUrlParams(PATTERN_PARAM_DEFAULTS, { resetKey: 'page' });
  const scopeFilter = readOneOf('scope', SCOPE_FILTERS, 'all');
  const originFilter = readOneOf('origin', ORIGIN_FILTERS, 'all');
  const sourceFilter = readOneOf('source', SOURCE_FILTERS, 'all');
  const audioFilter = readOneOf('audio', AUDIO_FILTERS, 'all');
  const categoryFilter = read('category');
  const showInactive = read('inactive') === '1';
  // ?q= belongs to the visible tab; the sponsors tab reads it itself.
  const [searchInput, setSearchInput, searchQuery] = useUrlSearch('q', { enabled: activeTab === 'patterns' });
  const [selectedPattern, setSelectedPattern] = useState<AdPattern | null>(null);
  const { sortBy: sortField, sortDirection, onSort: handleSort } = useUrlSort(SORT_FIELDS, 'created_at', 'desc');
  const [importOpen, setImportOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const limit = 20;


  const switchTab = (tab: PatternsTab) => {
    setSearchParams(tab === 'patterns' ? {} : { tab });
  };

  const queryClient = useQueryClient();
  // A pattern's category decides the segment action for every future match,
  // so it is editable from the list rather than only inside the detail modal.
  const categoryMutation = useMutation({
    mutationFn: ({ id, category }: { id: number; category: SegmentCategory | null }) =>
      updatePattern(id, { category }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['patterns'] }),
  });

  const { data: patterns, isLoading, error, refetch } = useQuery({
    queryKey: ['patterns', scopeFilter, showInactive, sourceFilter],
    queryFn: () => getPatterns({
      scope: scopeFilter === 'all' ? undefined : scopeFilter,
      active: showInactive ? undefined : true,
      source: sourceFilter === 'all' ? undefined : sourceFilter,
    }),
  });

  const { data: syncStatus, refetch: refetchSyncStatus } = useQuery({
    queryKey: ['communitySyncStatus'],
    queryFn: getCommunitySyncStatus,
    refetchInterval: 60_000,
  });

  const matchingOff = syncStatus?.communityPatternsMatchingEnabled === false;

  async function handleSyncNow() {
    try {
      await triggerCommunitySync();
      refetchSyncStatus();
      refetch();
    } catch (e) {
      // Errors surface via /community-patterns/sync-status lastError.
      console.error('Sync failed', e);
    }
  }

  async function handleToggleProtect(pattern: AdPattern) {
    try {
      if (pattern.protected_from_sync) {
        await unprotectPattern(pattern.id);
      } else {
        await protectPattern(pattern.id);
      }
      refetch();
    } catch (e) {
      console.error('Protect toggle failed', e);
    }
  }

  // Only the pending count feeds the tab badge here; a minute-old count is fine.
  const { data: cleanupStatus } = useQuery({
    queryKey: patternCleanupQueryKey,
    queryFn: getPatternCleanupStatus,
    staleTime: 60_000,
  });
  const cleanupPending = (cleanupStatus?.pending.total ?? 0) + (cleanupStatus?.sponsorPending?.total ?? 0);

  const { data: stats } = useQuery({
    queryKey: ['patternStats'],
    queryFn: getPatternStats,
  });

  const fetchedIdRef = useRef<string | null>(null);

  // Handle ?id= query param to open pattern detail. setSearchParams writes
  // router state, so this lives in an effect rather than running during render.
  useEffect(() => {
    // Consume ?id= only while the Patterns tab is visible: the detail modal renders inside the patterns
    // conditional, so consuming it on the ad-review tab would eat the deep link. Switching tabs re-runs this
    // effect and opens the modal then.
    if (activeTab !== 'patterns') return;
    const idParam = searchParams.get('id');
    if (!idParam || !patterns) return;
    const clearId = () => setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete('id');
      return next;
    });
    const id = parseInt(idParam);
    const pattern = patterns.find(p => p.id === id);
    if (pattern) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setSelectedPattern(pattern);
      clearId();
    } else if (fetchedIdRef.current !== idParam) {
      // Not in the filtered list (inactive, other scope): fetch it directly.
      fetchedIdRef.current = idParam;
      getPattern(id).then(setSelectedPattern).catch(() => undefined).finally(clearId);
    }
  }, [activeTab, patterns, searchParams, setSearchParams]);

  // Memoized so unrelated state changes (modal open, page flips) don't
  // re-filter and re-sort; the copy keeps the sort off any shared array.
  const sortedPatterns = useMemo(() => {
    const filtered = patterns?.filter(pattern => {
      if (originFilter === 'user' && pattern.created_by !== 'user') return false;
      if (originFilter === 'auto' && pattern.created_by === 'user') return false;
      if (categoryFilter === UNSET_CATEGORY && pattern.category) return false;
      if (categoryFilter && categoryFilter !== UNSET_CATEGORY
          && pattern.category !== categoryFilter) return false;
      // A missing summary (older data) counts as no audio.
      const audioState = pattern.audio?.state ?? 'none';
      if (audioFilter === 'has' && audioState === 'none') return false;
      if ((audioFilter === 'on' || audioFilter === 'off' || audioFilter === 'none')
          && audioState !== (audioFilter === 'on' ? 'active' : audioFilter)) return false;
      if (searchQuery) {
        const query = searchQuery.toLowerCase();
        return (
          pattern.id.toString().includes(query) ||
          pattern.sponsor?.toLowerCase().includes(query) ||
          pattern.text_template?.toLowerCase().includes(query) ||
          pattern.network_id?.toLowerCase().includes(query) ||
          pattern.dai_platform?.toLowerCase().includes(query) ||
          pattern.podcast_id?.toLowerCase().includes(query)
        );
      }
      return true;
    });
    return filtered && [...filtered].sort((a, b) => {
      const aVal = a[sortField];
      const bVal = b[sortField];

      if (aVal === null || aVal === undefined) return 1;
      if (bVal === null || bVal === undefined) return -1;

      let comparison: number;
      if (typeof aVal === 'string' && typeof bVal === 'string') {
        comparison = aVal.localeCompare(bVal);
      } else if (typeof aVal === 'number' && typeof bVal === 'number') {
        comparison = aVal - bVal;
      } else {
        comparison = String(aVal).localeCompare(String(bVal));
      }

      return sortDirection === 'asc' ? comparison : -comparison;
    });
  }, [patterns, originFilter, categoryFilter, audioFilter, searchQuery, sortField, sortDirection]);

  // Pagination
  const totalPages = Math.ceil((sortedPatterns?.length || 0) / limit);
  const page = readPage('page', totalPages);
  const setPage = (next: number) => write({ page: String(next) });
  const paginatedPatterns = sortedPatterns?.slice((page - 1) * limit, page * limit);

  const categorySelect = (pattern: AdPattern, className: string) => (
    <select
      aria-label={`Category for pattern ${pattern.id}`}
      value={pattern.category ?? ''}
      disabled={categoryMutation.isPending}
      onChange={(e) => categoryMutation.mutate({
        id: pattern.id,
        category: e.target.value === '' ? null : (e.target.value as SegmentCategory),
      })}
      className={`${selectBase} ${className} disabled:opacity-50`}
    >
      <option value="">Uncategorized</option>
      {SEGMENT_CATEGORIES.map((c) => (
        <option key={c} value={c}>{SEGMENT_CATEGORY_LABELS[c]}</option>
      ))}
    </select>
  );

  return (
    <div>
      <div className={pageHeader}>
        <h1 className={pageTitle}>Patterns</h1>
        {activeTab === 'patterns' && (
          <div className="flex flex-wrap items-center gap-2 sm:gap-3 text-sm sm:justify-end">
            <span className="text-muted-foreground">
              {sortedPatterns?.length || 0} patterns
            </span>
            {syncStatus?.lastRun && (
              <DemoDisabled>
                <button
                  type="button"
                  onClick={handleSyncNow}
                  className={`${btnBase} ${btnOutline}`}
                  title={syncStatus.lastError
                    ? `Last error: ${syncStatus.lastError}`
                    : `Last synced ${new Date(syncStatus.lastRun).toLocaleString()}. Sync now.`}
                >
                  <RefreshCw className="w-4 h-4" aria-hidden="true" /> Synced
                  <span className="hidden sm:inline">
                    {' '}{new Date(syncStatus.lastRun).toLocaleDateString()}
                  </span>
                </button>
              </DemoDisabled>
            )}
            <button
              type="button"
              onClick={() => setImportOpen(true)}
              className={`${btnBase} ${btnOutline}`}
            >
              Import
            </button>
            <button
              type="button"
              onClick={() => setExportOpen(true)}
              className={`${btnBase} ${btnOutline}`}
            >
              Export
            </button>
          </div>
        )}
      </div>
      <PatternImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onComplete={() => refetch()}
      />
      <PatternExportDialog
        open={exportOpen}
        patterns={sortedPatterns || []}
        onClose={() => setExportOpen(false)}
      />

      <PageTabs id="patterns" label="Pattern sections" active={activeTab} onChange={switchTab} tabs={[
        { value: 'patterns', label: 'Patterns' },
        { value: 'detected-ads', label: 'Detected ads' },
        { value: 'ad-review', label: 'Ad review' },
        { value: 'cleanup', label: 'Cleanup', accessibleLabel: cleanupPending > 0 ? `Cleanup, ${cleanupPending} pending` : undefined,
          badge: cleanupPending > 0 ? <span className={`ml-2 ${countPill} ${tint.warning}`}>{cleanupPending}</span> : undefined },
        { value: 'sponsors', label: 'Sponsors' },
      ]} />
      <div role="tabpanel" id={`patterns-panel-${activeTab}`} aria-labelledby={`patterns-tab-${activeTab}`} tabIndex={0}>
      {activeTab === 'detected-ads' && <DetectedAdsTab />}
      {activeTab === 'ad-review' && <AdReviewTab />}
      {activeTab === 'cleanup' && <CleanupTab />}
      {activeTab === 'sponsors' && <SponsorsSection />}

      {activeTab === 'patterns' && (<>

      {matchingOff && (
        <div role="status" className="mb-4 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-foreground">
          Synced patterns are not used to find ads. They stay on this instance and keep syncing.{' '}
          <Link to="/settings" className="text-primary underline underline-offset-2">Change this in Settings</Link>.
        </div>
      )}

      <UnresolvedCorrectionsPanel />

      {isLoading && <SkeletonRows count={6} />}
      {error && (
        <div className="text-center py-12">
          <p className="text-destructive">{patterns ? 'Patterns could not be refreshed. Showing the last loaded list.' : 'Could not load patterns.'}</p>
        </div>
      )}
      {!isLoading && patterns && (<>

      {/* Stats Summary */}
      {stats && (
        <section aria-label="Pattern statistics" className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-4 mb-6">
          <StatTile label="Total" value={stats.total} />
          <StatTile label="Active" value={stats.active} tone="success" />
          <StatTile label="Global" value={stats.by_scope.global} />
          <StatTile label="Network" value={stats.by_scope.network} />
          <StatTile label="Ad platform" value={stats.by_scope.platform} />
          <StatTile label="Podcast" value={stats.by_scope.podcast} />
          <StatTile label="Unknown sponsor" value={stats.no_sponsor} tone={stats.no_sponsor > 0 ? 'warning' : 'default'} />
          <StatTile label="High false positives" value={stats.high_false_positive_count}
            tone={stats.high_false_positive_count > 0 ? 'destructive' : 'default'} />
        </section>
      )}

      {/* Merge suggestions (#399): same-sponsor near-duplicate clusters */}
      <PatternMergeSuggestions onMerged={() => refetch()} />

      {/* Filters */}
      <div className="bg-card rounded-lg border border-border p-4 mb-6">
        <div className={`${filterGrid} lg:grid-cols-5`}>
          {/* Scope filter */}
          <div className="min-w-0">
            <label htmlFor="patterns-scope" className={filterLabel}>Scope</label>
            <select
              id="patterns-scope"
              value={scopeFilter}
              onChange={(e) => write({ scope: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              {SCOPE_FILTERS.map((scope) => (
                <option key={scope} value={scope}>{SCOPE_LABELS[scope]}</option>
              ))}
            </select>
          </div>

          {/* Origin filter */}
          <div className="min-w-0">
            <label htmlFor="patterns-origin" className={filterLabel}>Origin</label>
            <select
              id="patterns-origin"
              value={originFilter}
              onChange={(e) => write({ origin: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              <option value="all">All</option>
              <option value="auto">Auto</option>
              <option value="user">Manual</option>
            </select>
          </div>

          {/* Source filter */}
          <div className="min-w-0">
            <label htmlFor="patterns-source" className={filterLabel}>Source</label>
            <select
              id="patterns-source"
              value={sourceFilter}
              onChange={(e) => write({ source: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              <option value="all">All</option>
              <option value="local">Local</option>
              <option value="community">Community</option>
              <option value="imported">Imported</option>
            </select>
          </div>

          {/* Category filter */}
          <div className="min-w-0">
            <label htmlFor="patterns-category" className={filterLabel}>Category</label>
            <select
              id="patterns-category"
              value={categoryFilter}
              onChange={(e) => write({ category: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              {SEGMENT_CATEGORY_FILTER_OPTIONS.map(([value, label]) => (
                <option key={value || 'all'} value={value}>{label}</option>
              ))}
            </select>
          </div>

          {/* Audio filter */}
          <div className="min-w-0">
            <label htmlFor="patterns-audio" className={filterLabel}>Audio</label>
            <select
              id="patterns-audio"
              value={audioFilter}
              onChange={(e) => write({ audio: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              <option value="all">All</option>
              <option value="has">Has audio</option>
              <option value="on">Audio on</option>
              <option value="off">Audio off</option>
              <option value="none">No audio</option>
            </select>
          </div>

          {/* Show inactive toggle */}
          <Checkbox
            className="min-h-11 self-end pb-1"
            checked={showInactive}
            onChange={(v) => write({ inactive: v ? '1' : '' })}
            label="Show inactive"
            labelClassName="text-sm text-muted-foreground"
          />

          {/* Search */}
          <div className="min-w-0 min-[375px]:col-span-2 lg:col-span-4">
            <label htmlFor="patterns-search" className={filterLabel}>Search</label>
            <input
              id="patterns-search"
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search by sponsor, text, network..."
              aria-label="Search patterns"
              className={`${filterControl} ${inputBase}`}
            />
          </div>
        </div>
      </div>

      <SortControls className="xl:hidden" field={sortField} direction={sortDirection} onSort={handleSort} options={[
        { value: 'created_at', label: 'Created' }, { value: 'last_matched_at', label: 'Last matched' },
        { value: 'id', label: 'ID' }, { value: 'scope', label: 'Scope' }, { value: 'sponsor', label: 'Sponsor' },
        { value: 'confirmation_count', label: 'Confirmed' }, { value: 'false_positive_count', label: 'False positives' },
      ]} />
      {/* Card layout: the 11-column table needs about 1140 CSS px with touch-sized controls */}
      {/* Row gap lives on the cards: a subgrid row gap would also pad their empty rows */}
      <div className={`xl:hidden ${cardGrid} gap-y-0 mb-1`}>
        {paginatedPatterns?.map((pattern) => (
          // Subgrid: neighbors share row heights. Every card renders exactly 9 direct children; keep row-span-9 equal to that count (test-enforced)
          <div
            key={pattern.id}
            className={`${rowCard} mb-3 row-span-9 grid min-w-0 cursor-pointer grid-cols-[minmax(0,1fr)] grid-rows-subgrid hover:bg-accent/50 transition-colors`}
            onClick={() => setSelectedPattern(pattern)}
          >
            {/* The podcast badge truncates; the category and status badges keep their size */}
            <div className="flex min-w-0 items-center gap-2">
              <span className="shrink-0 text-xs font-mono text-muted-foreground">#{pattern.id}</span>
              <div className="min-w-0 flex-1"><ScopeBadge pattern={pattern} truncate /></div>
              <div className="flex shrink-0 items-center gap-2">
                <SegmentCategoryBadge category={pattern.category} />
                <ActiveBadge active={pattern.is_active} />
              </div>
            </div>
            <div className={`flex min-w-0 flex-wrap items-center gap-2 ${hasExtraBadges(pattern) ? 'pt-2' : ''}`}>
              {pattern.created_by === 'user' && (
                <Badge tone="warning" title="Manual">Manual</Badge>
              )}
              {pattern.source === PATTERN_SOURCE_COMMUNITY && pattern.community_id && (
                <CommunityBadge
                  communityId={pattern.community_id}
                  version={pattern.version}
                  protected={!!pattern.protected_from_sync}
                />
              )}
              {pattern.source === PATTERN_SOURCE_COMMUNITY && (
                <PatternTrustBadge trust={pattern.trust} />
              )}
              {isSwitchedOff(pattern, matchingOff) && (
                <Badge tone="warning" title="Community patterns are switched off for matching">Not used for matching</Badge>
              )}
            </div>
            <button
              type="button"
              aria-label={`View pattern ${pattern.id}: ${pattern.sponsor || 'Unknown sponsor'}`}
              className={`${tableLink} mt-2 block w-full truncate text-left text-sm font-medium`}
              title={pattern.sponsor || undefined}
              onClick={(e) => { e.stopPropagation(); setSelectedPattern(pattern); }}
            >
              {pattern.sponsor || '(Unknown)'}
            </button>
            <div className="mt-1 min-h-4 truncate text-xs text-muted-foreground" title={pattern.text_template || undefined}>
              {pattern.text_template && `${pattern.text_template.substring(0, 80)}...`}
            </div>
            {/* Stops the card click: the select is its own control */}
            <div className="my-3 flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <span className="text-xs text-muted-foreground shrink-0">Category</span>
              {categorySelect(pattern, 'min-w-0 flex-1 max-w-[11rem]')}
            </div>
            <div className="flex gap-x-4 text-xs">
              <span className="shrink-0 whitespace-nowrap text-success">
                Confirmed: {pattern.confirmation_count}
              </span>
              <span
                className={`min-w-0 truncate ${pattern.false_positive_count > 0 ? 'text-destructive' : 'text-muted-foreground'}`}
                title={`False positives: ${pattern.false_positive_count}`}
              >
                False positives: {pattern.false_positive_count}
              </span>
            </div>
            <div className="mt-1 flex gap-x-4 text-xs text-muted-foreground">
              <span className="shrink-0 whitespace-nowrap">Created: <ShortDate value={pattern.created_at} /></span>
              <span className="min-w-0 truncate">Last matched: <ShortDate value={pattern.last_matched_at} /></span>
            </div>
            <div
              data-testid={`pattern-card-audio-${pattern.id}`}
              className="mt-2 truncate text-xs text-muted-foreground"
              title={`Audio: ${audioSummaryLabel(pattern.audio)}`}
            >
              Audio: {audioSummaryLabel(pattern.audio)}
            </div>
            <div className={`flex items-center gap-2 ${pattern.source === PATTERN_SOURCE_COMMUNITY ? 'pt-2' : ''}`}>
              {pattern.source === PATTERN_SOURCE_COMMUNITY && (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); handleToggleProtect(pattern); }}
                    className={`${btnBase} ${btnOutline}`}
                  >
                    {pattern.protected_from_sync ? 'Unprotect' : 'Protect from sync'}
                  </button>
                </DemoDisabled>
              )}
            </div>
          </div>
        ))}
        {paginatedPatterns?.length === 0 && (
          <div className={`${rowCard} mb-3 min-[600px]:col-span-2 p-8 text-center text-muted-foreground`}>
            {patterns.length === 0 ? 'No patterns yet.' : 'No patterns match these filters.'}
          </div>
        )}
      </div>

      {/* Desktop Table Layout */}
      <div className={`hidden xl:block ${tableCard}`}>
        <div className="overflow-x-auto" role="region" aria-label="Patterns table" tabIndex={0}>
          <table className="w-full table-fixed min-w-[1210px]">
            <colgroup>
              {COLUMN_WIDTHS.map((w, i) => (
                <col key={i} className={w} />
              ))}
            </colgroup>
            <thead className={tableHead}>
              <tr>
                <SortHeader field="id" label="ID" className={padCompact} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="scope" label="Scope" className={padCompact} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="sponsor" label="Sponsor" className={padCompact} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <th className={thCompact}>
                  Category
                </th>
                <th className={thCompact}>
                  Audio
                </th>
                <SortHeader field="confirmation_count" label="Confirmed" align="right" className={`${padCompact} whitespace-nowrap`} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="false_positive_count" label="False pos." fullLabel="False positives" align="right" className={`${padCompact} whitespace-nowrap`} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="created_at" label="Created" className={`${padCompact} whitespace-nowrap`} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="last_matched_at" label="Last matched" className={`${padCompact} whitespace-nowrap`} sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <th className={thCompact}>
                  Status
                </th>
                <th className={thCompact}>
                  Actions
                </th>
              </tr>
            </thead>
            <tbody className={tableBody}>
              {paginatedPatterns?.map((pattern) => (
                <tr
                  key={pattern.id}
                  className={`${tableRow} cursor-pointer`}
                  onClick={() => setSelectedPattern(pattern)}
                >
                  <td className={`${tdCompact} whitespace-nowrap text-sm font-mono text-muted-foreground`}>
                    #{pattern.id}
                  </td>
                  <td className={`${tdCompact} text-sm overflow-hidden`}>
                    <div className="flex items-center gap-1 flex-wrap">
                      <ScopeBadge pattern={pattern} truncate />
                      <SegmentCategoryBadge category={pattern.category} />
                      {pattern.created_by === 'user' && (
                        <Badge tone="warning" title="Manual">Manual</Badge>
                      )}
                      {pattern.source === PATTERN_SOURCE_COMMUNITY && pattern.community_id && (
                        <CommunityBadge
                          communityId={pattern.community_id}
                          version={pattern.version}
                          protected={!!pattern.protected_from_sync}
                        />
                      )}
                      {pattern.source === PATTERN_SOURCE_COMMUNITY && (
                        <PatternTrustBadge trust={pattern.trust} />
                      )}
                      {isSwitchedOff(pattern, matchingOff) && (
                        <Badge tone="warning" title="Community patterns are switched off for matching">Not used for matching</Badge>
                      )}
                    </div>
                  </td>
                  <td className={`${tdCompact} text-sm overflow-hidden`}>
                    <button
                      type="button"
                      aria-label={`View pattern ${pattern.id}: ${pattern.sponsor || 'Unknown sponsor'}`}
                      title={pattern.sponsor || undefined}
                      className={`${tableLink} max-w-full text-left text-sm font-medium truncate`}
                      onClick={(e) => { e.stopPropagation(); setSelectedPattern(pattern); }}
                    >
                      {pattern.sponsor || '(Unknown)'}
                    </button>
                    {pattern.text_template && (
                      <div className="text-xs text-muted-foreground truncate" title={pattern.text_template}>
                        {pattern.text_template.substring(0, 60)}...
                      </div>
                    )}
                  </td>
                  {/* Stops the row click: the select is its own control, not
                      a way into the detail modal. */}
                  <td className={`${tdCompact} whitespace-nowrap`} onClick={(e) => e.stopPropagation()}>
                    {categorySelect(pattern, 'w-full min-w-0')}
                  </td>
                  <td className={`${tdCompact} text-sm text-muted-foreground`}>
                    {audioSummaryLabel(pattern.audio)}
                  </td>
                  <td className={tdCompactNum}>
                    <span className="text-sm text-success font-medium">
                      {pattern.confirmation_count}
                    </span>
                  </td>
                  <td className={tdCompactNum}>
                    <span className={`text-sm font-medium ${
                      pattern.false_positive_count > 0
                        ? 'text-destructive'
                        : 'text-muted-foreground'
                    }`}>
                      {pattern.false_positive_count}
                    </span>
                  </td>
                  <td className={`${tdCompact} text-sm text-muted-foreground whitespace-nowrap tabular-nums`}>
                    <ShortDate value={pattern.created_at} />
                  </td>
                  <td className={`${tdCompact} text-sm text-muted-foreground whitespace-nowrap tabular-nums`}>
                    <ShortDate value={pattern.last_matched_at} />
                  </td>
                  <td className={`${tdCompact} whitespace-nowrap`}>
                    <ActiveBadge active={pattern.is_active} />
                  </td>
                  <td className={`${tdCompact} whitespace-nowrap text-xs`}>
                    {pattern.source === PATTERN_SOURCE_COMMUNITY && (
                      <DemoDisabled>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); handleToggleProtect(pattern); }}
                          className={`${tableActionBtn} ${btnOutline} ${focusRing}`}
                        >
                          {pattern.protected_from_sync ? 'Unprotect' : 'Protect'}
                        </button>
                      </DemoDisabled>
                    )}
                  </td>
                </tr>
              ))}
              {paginatedPatterns?.length === 0 && (
                <tr>
                  <td colSpan={11} className={tdEmpty}>
                    {patterns.length === 0 ? 'No patterns yet.' : 'No patterns match these filters.'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Pagination */}
      <Pagination page={page} totalPages={totalPages} total={sortedPatterns?.length || 0} onPage={setPage} />

      {/* Detail Modal */}
      {selectedPattern && (
        <PatternDetailModal
          pattern={selectedPattern}
          onClose={() => setSelectedPattern(null)}
          onSave={() => {
            refetch();
            setSelectedPattern(null);
          }}
        />
      )}

      </>)}
      </>)}
      </div>
    </div>
  );
}

export default PatternsPage;
