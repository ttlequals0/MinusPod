import { Fragment, lazy, Suspense, useState, useEffect, useMemo, useRef } from 'react';
import PageTabs from '../components/PageTabs';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router';
import { useUrlParams, useUrlSearch, useUrlSort } from '../hooks/useUrlParams';
import {
  getPatterns, getPattern, getPatternStats, AdPattern, updatePattern,
  protectPattern, unprotectPattern, isAdSievePattern,
} from '../api/patterns';
import { getErrorMessage } from '../api/client';
import { PATTERNS_KEY } from '../api/patternQueries';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import PatternDetailModal from '../components/PatternDetailModal';
import PatternMergeSuggestions from '../components/PatternMergeSuggestions';
import { SkeletonRows } from '../components/Skeleton';
import { Pagination } from '../components/Pagination';
import { tableBody, tableCard, tableHead, tableRow, tableLink, tdEmpty, thCompact, padCompact, tdCompact, tdCompactNum, rowCard, cardGrid } from '../components/tableStyles';
import { SortHeader } from '../components/SortHeader';
import SortControls from '../components/SortControls';
import { ScopeBadge } from '../components/ScopeBadge';
import { CARD_STATE_ORDER, PatternStateCell, patternStateItems } from '../components/PatternStateCell';
import { SwapLabel } from '../components/SwapLabel';
import { ActionRow, ACTION_GROW } from '../components/ActionRow';
import { ResponsiveLabel } from '../components/ResponsiveLabel';
import { PatternSourceBadge } from '../components/PatternSourceBadge';
import AdSieveVoteButtons from '../components/AdSieveVoteButtons';
import { SegmentCategoryBadge } from '../components/SegmentCategoryBadge';
import { AdSieveShareInfoModal, SHARE_LABEL, shareButtonTitle } from '../components/AdSieveShareInfoModal';
import { ShareButtonContent } from '../components/AdSieveIcon';
import { PatternImportDialog } from '../components/PatternImportDialog';
import { formatDateShort, formatDateTime, plural } from '../utils/format';
import { audioSummaryLabel } from '../utils/patternAudio';
import { patternSearchRank } from '../utils/patternSearch';
import {
  SEGMENT_CATEGORY_FILTER_OPTIONS, UNSET_CATEGORY, patternSubjectName,
} from '../utils/segmentCategory';
import AdReviewTab from './patterns/AdReviewTab';
import DetectedAdsTab from './patterns/DetectedAdsTab';
import CleanupTab from './patterns/CleanupTab';
import { SponsorsSection } from './SponsorsPage';
import { getPatternCleanupStatus, patternCleanupQueryKey } from '../api/patternCleanup';
import UnresolvedCorrectionsPanel from './patterns/UnresolvedCorrectionsPanel';
import StatTile from '../components/StatTile';
import Checkbox from '../components/Checkbox';
import {
  SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, type SegmentCategory,
} from '../utils/segmentCategory';
import { ActiveBadge } from '../components/ActiveBadge';
import { btnBase, btnOutline } from '../components/buttonStyles';
import { focusRing, inputBase, selectBase, filterGrid, filterLabel, filterControl } from '../components/fieldStyles';
import { countPill, tint } from '../components/badgeStyles';
import { pageHeader, pageTitle, pageDescription } from '../components/pageStyles';
import { tableActionBtn } from '../components/rowActionStyles';
import { DemoDisabled } from '../components/DemoDisabled';
import CloseButton from '../components/CloseButton';

type ScopeFilter = 'all' | 'global' | 'network' | 'platform' | 'podcast';
type OriginFilter = 'all' | 'auto' | 'user';
type SourceFilter = 'all' | 'local' | 'community' | 'imported' | 'sponsorblock';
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
const SOURCE_FILTERS: readonly SourceFilter[] = ['all', 'local', 'community', 'imported', 'sponsorblock'];

// Page, filters, search and sort live in the URL so Back and reload return to the same place.
const PATTERN_PARAM_DEFAULTS = {
  page: '1', scope: 'all', origin: 'all', source: 'all', audio: 'all', category: '', inactive: '',
};

// Column widths in px, Sponsor (index 3) unsized so it takes the spare width. Sortable headers
// leave room for label, sort arrow and padding; the table's min-w is these plus about 96px for Sponsor.
const COLUMN_WIDTHS = ['w-[60px]', 'w-[156px]', 'w-[112px]', '', 'w-[166px]', 'w-[76px]', 'w-[92px]', 'w-[96px]', 'w-[88px]', 'w-[112px]', 'w-[72px]', 'w-20'];

const PatternExportDialog = lazy(() => import('../components/PatternExportDialog').then(
  (module) => ({ default: module.PatternExportDialog }),
));

const PROTECT_LABEL = 'Protect from sync';
// The card row's vote pair has a 44 px floor each; Unprotect at normal padding needs 7rem beside it.
const TIGHT_PROTECT = '@max-[calc(7rem+max(44px,2.5rem)*2-1px)]:px-1.5';
function ProtectLabel() {
  return <ResponsiveLabel full={PROTECT_LABEL} short="Protect" at="protect" />;
}

// Short date with the full date and time as its tooltip, `-` when missing.
function ShortDate({ value }: { value: string | null }) {
  return <span title={value ? formatDateTime(value) : undefined}>{formatDateShort(value)}</span>;
}

// An unprotected AdSieve pattern is left out of matching while the kill switch is off.
const isSwitchedOff = (p: AdPattern, matchingOff: boolean) =>
  matchingOff && isAdSievePattern(p) && !p.protected_from_sync;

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
  const [shareOpen, setShareOpen] = useState(false);
  const [protectError, setProtectError] = useState<string | null>(null);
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
    queryKey: [...PATTERNS_KEY, scopeFilter, showInactive, sourceFilter],
    queryFn: () => getPatterns({
      scope: scopeFilter === 'all' ? undefined : scopeFilter,
      active: showInactive ? undefined : true,
      source: sourceFilter === 'all' ? undefined : sourceFilter,
    }),
  });

  // The open dialog reads its pattern by id, so a vote that drops the row from the list still shows.
  const { data: openPattern } = useQuery({
    queryKey: [...PATTERNS_KEY, 'detail', selectedPattern?.id],
    queryFn: () => getPattern(selectedPattern!.id),
    enabled: selectedPattern !== null,
    // Seeded from the row that was opened; only an invalidation (a vote, protect or edit) fetches it again.
    initialData: selectedPattern ?? undefined,
    staleTime: 30_000,
    gcTime: 0,
  });

  const { matchingOff, canContribute, consent, isPending: consentPending, isError: consentError } = useCommunitySyncStatus();

  async function handleToggleProtect(pattern: AdPattern) {
    setProtectError(null);
    try {
      if (pattern.protected_from_sync) {
        await unprotectPattern(pattern.id);
      } else {
        await protectPattern(pattern.id);
      }
      queryClient.invalidateQueries({ queryKey: PATTERNS_KEY });
    } catch (e) {
      setProtectError(getErrorMessage(e, 'Could not update pattern protection.'));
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
    if (!patterns) return undefined;
    const query = searchQuery.trim().toLowerCase();
    const ranked: { pattern: AdPattern; rank: number }[] = [];
    for (const pattern of patterns) {
      if (originFilter === 'user' && pattern.created_by !== 'user') continue;
      if (originFilter === 'auto' && pattern.created_by === 'user') continue;
      if (categoryFilter === UNSET_CATEGORY && pattern.category) continue;
      if (categoryFilter && categoryFilter !== UNSET_CATEGORY
          && pattern.category !== categoryFilter) continue;
      // A missing summary (older data) counts as no audio.
      const audioState = pattern.audio?.state ?? 'none';
      if (audioFilter === 'has' && audioState === 'none') continue;
      if ((audioFilter === 'on' || audioFilter === 'off' || audioFilter === 'none')
          && audioState !== (audioFilter === 'on' ? 'active' : audioFilter)) continue;
      const rank = query ? patternSearchRank(pattern, query) : 0;
      if (rank === null) continue;
      ranked.push({ pattern, rank });
    }
    return ranked.sort((x, y) => {
      // An active search groups by match rank before the chosen sort.
      if (x.rank !== y.rank) return x.rank - y.rank;
      const a = x.pattern;
      const b = y.pattern;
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
    }).map((x) => x.pattern);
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
        <div className="min-w-0">
          <h1 className={pageTitle}>Patterns</h1>
          {activeTab === 'patterns' && <p className={pageDescription}>{plural(sortedPatterns?.length ?? 0, 'pattern')}</p>}
        </div>
        {activeTab === 'patterns' && (
          // Phones: one full-width row whose buttons share the space; the container width picks the label that fits.
          <ActionRow variant="header">
            <button
              type="button"
              onClick={() => setImportOpen(true)}
              className={`${btnBase} ${btnOutline} ${ACTION_GROW}`}
            >
              Import
            </button>
            <button
              type="button"
              onClick={() => setExportOpen(true)}
              className={`${btnBase} ${btnOutline} ${ACTION_GROW}`}
            >
              Export
            </button>
            <button
              type="button"
              aria-label={SHARE_LABEL}
              onClick={() => setShareOpen(true)}
              disabled={consentPending || consentError}
              title={shareButtonTitle(consentPending, consentError)}
              className={`${btnBase} ${btnOutline} ${ACTION_GROW}`}
            >
              <ShareButtonContent />
            </button>
          </ActionRow>
        )}
      </div>
      <PatternImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onComplete={() => refetch()}
      />
      {shareOpen && canContribute && (
        <Suspense fallback={null}>
          <PatternExportDialog
            open
            initialDestination="community"
            checkOnOpen
            patterns={sortedPatterns || []}
            onClose={() => setShareOpen(false)}
            onOpenPattern={setSelectedPattern}
          />
        </Suspense>
      )}
      {shareOpen && !canContribute && <AdSieveShareInfoModal consent={consent} onClose={() => setShareOpen(false)} />}
      {exportOpen && (
        <Suspense fallback={null}>
          <PatternExportDialog
            open
            patterns={sortedPatterns || []}
            onClose={() => setExportOpen(false)}
            onOpenPattern={setSelectedPattern}
          />
        </Suspense>
      )}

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
          "Use AdSieve patterns to find ads" is off, so AdSieve patterns are not matched.{' '}
          <Link to="/settings#adsieve" className="text-primary underline underline-offset-2">Change this in Settings</Link>.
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
          <StatTile label="Global" value={stats.by_scope.global ?? 0} />
          <StatTile label="Network" value={stats.by_scope.network ?? 0} />
          <StatTile label="Ad platform" value={stats.by_scope.platform ?? 0} />
          <StatTile label="Podcast" value={stats.by_scope.podcast ?? 0} />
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
              <option value="community">AdSieve</option>
              <option value="imported">Imported</option>
              <option value="sponsorblock">SponsorBlock</option>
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

      {protectError && (
        <div role="alert" className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive-on-tint">
          <span>{protectError}</span>
          <CloseButton onClick={() => setProtectError(null)} label="Dismiss error" />
        </div>
      )}

      <SortControls className="xl:hidden" field={sortField} direction={sortDirection} onSort={handleSort} options={[
        { value: 'created_at', label: 'Created' }, { value: 'last_matched_at', label: 'Last matched' },
        { value: 'id', label: 'ID' }, { value: 'scope', label: 'Scope' }, { value: 'sponsor', label: 'Sponsor' },
        { value: 'confirmation_count', label: 'Confirmed' }, { value: 'false_positive_count', label: 'False positives' },
      ]} />
      {/* Card layout: the 12-column table needs about 1140 CSS px with touch-sized controls */}
      {/* Row gap lives on the cards: a subgrid row gap would also pad their empty rows */}
      <div className={`xl:hidden ${cardGrid} gap-y-0 mb-1`}>
        {paginatedPatterns?.map((pattern) => (
          // Subgrid: neighbors share row heights. Every card renders exactly 9 direct children; keep row-span-9 equal to that count (test-enforced)
          <div
            key={pattern.id}
            data-testid="pattern-card"
            className={`${rowCard} mb-3 row-span-9 grid min-w-0 cursor-pointer grid-cols-[minmax(0,1fr)] grid-rows-subgrid hover:bg-accent/50 transition-colors`}
            onClick={() => setSelectedPattern(pattern)}
          >
            {/* One left-aligned wrapping row: a second line starts at the left edge. The scope badge truncates and the rest keep their size */}
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="shrink-0 text-xs font-mono text-muted-foreground">#{pattern.id}</span>
              <div className="min-w-0 max-w-full"><ScopeBadge pattern={pattern} truncate /></div>
              <PatternSourceBadge pattern={pattern} />
              <SegmentCategoryBadge category={pattern.category} />
              <ActiveBadge active={pattern.is_active} />
            </div>
            {/* Always rendered, 28 px reserved, so cards with and without a state badge are equally tall; several badges wrap and grow it */}
            <div className="flex min-h-7 min-w-0 flex-wrap items-center gap-2 pt-2">
              {patternStateItems(pattern, isSwitchedOff(pattern, matchingOff), CARD_STATE_ORDER)
                .map((item) => <Fragment key={item.key}>{item.node}</Fragment>)}
            </div>
            <button
              type="button"
              aria-label={`View pattern ${pattern.id}: ${patternSubjectName(pattern.sponsor, pattern.category, pattern.source) ?? 'Unknown sponsor'}`}
              className={`${tableLink} mt-2 block w-full truncate text-left text-sm font-medium`}
              title={pattern.sponsor || undefined}
              onClick={(e) => { e.stopPropagation(); setSelectedPattern(pattern); }}
            >
              {patternSubjectName(pattern.sponsor, pattern.category, pattern.source) ?? '(Unknown)'}
            </button>
            <div className="mt-1 min-h-4 truncate text-xs text-muted-foreground" title={pattern.text_template || undefined}>
              {pattern.text_template && (pattern.text_template.length > 80 ? `${pattern.text_template.substring(0, 80)}...` : pattern.text_template)}
            </div>
            {/* Stops the card click: the select is its own control */}
            <div className="my-3 flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <span className="text-xs text-muted-foreground shrink-0">Category</span>
              {categorySelect(pattern, 'min-w-0 flex-1 max-w-[11rem]')}
            </div>
            <div className="flex flex-wrap gap-x-4 text-xs">
              <span className="whitespace-nowrap text-success">
                Confirmed: {pattern.confirmation_count}
              </span>
              <span className={`whitespace-nowrap ${pattern.false_positive_count > 0 ? 'text-destructive' : 'text-muted-foreground'}`}>
                False positives: {pattern.false_positive_count}
              </span>
            </div>
            {/* One date per line below 360 px, so a missing date does not change the card height there */}
            <div className="mt-1 flex flex-col text-xs text-muted-foreground min-[360px]:flex-row min-[360px]:flex-wrap min-[360px]:gap-x-4">
              <span className="whitespace-nowrap">Created: <ShortDate value={pattern.created_at} /></span>
              <span className="whitespace-nowrap">Last matched: <ShortDate value={pattern.last_matched_at} /></span>
            </div>
            <div
              data-testid={`pattern-card-audio-${pattern.id}`}
              className="mt-2 truncate text-xs text-muted-foreground"
              title={`Audio: ${audioSummaryLabel(pattern.audio)}`}
            >
              Audio: {audioSummaryLabel(pattern.audio)}
            </div>
            <ActionRow variant="end" className={isAdSievePattern(pattern) ? 'pt-2' : ''}>
              {isAdSievePattern(pattern) && (
                <DemoDisabled>
                  <button
                    type="button"
                    aria-label={pattern.protected_from_sync ? 'Unprotect' : PROTECT_LABEL}
                    title={pattern.protected_from_sync ? 'Unprotect' : PROTECT_LABEL}
                    onClick={(e) => { e.stopPropagation(); handleToggleProtect(pattern); }}
                    className={`${btnBase} ${btnOutline} mr-auto min-w-0 justify-center ${TIGHT_PROTECT}`}
                  >
                    <SwapLabel
                      label={pattern.protected_from_sync ? 'Unprotect' : <ProtectLabel />}
                      sizer={<ProtectLabel />}
                    />
                  </button>
                </DemoDisabled>
              )}
              <AdSieveVoteButtons pattern={pattern} variant="card" />
            </ActionRow>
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
                <th className={thCompact}>
                  Source
                </th>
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
                    <PatternStateCell pattern={pattern} switchedOff={isSwitchedOff(pattern, matchingOff)} />
                  </td>
                  <td className={`${tdCompact} whitespace-nowrap`}><PatternSourceBadge pattern={pattern} /></td>
                  <td className={`${tdCompact} text-sm overflow-hidden`}>
                    <button
                      type="button"
                      aria-label={`View pattern ${pattern.id}: ${patternSubjectName(pattern.sponsor, pattern.category, pattern.source) ?? 'Unknown sponsor'}`}
                      title={pattern.sponsor || undefined}
                      className={`${tableLink} max-w-full text-left text-sm font-medium truncate`}
                      onClick={(e) => { e.stopPropagation(); setSelectedPattern(pattern); }}
                    >
                      {patternSubjectName(pattern.sponsor, pattern.category, pattern.source) ?? '(Unknown)'}
                    </button>
                    {pattern.text_template && (
                      <div className="text-xs text-muted-foreground truncate" title={pattern.text_template}>
                        {pattern.text_template.length > 60 ? `${pattern.text_template.substring(0, 60)}...` : pattern.text_template}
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
                    {isAdSievePattern(pattern) && (
                      <div className="flex flex-col items-start gap-1">
                        <DemoDisabled>
                          <button
                            type="button"
                            onClick={(e) => { e.stopPropagation(); handleToggleProtect(pattern); }}
                            className={`${tableActionBtn} ${btnOutline} ${focusRing} px-1! min-w-[calc(var(--spacing)*7*2+var(--spacing)*1.5)]`}
                          >
                            <SwapLabel label={pattern.protected_from_sync ? 'Unprotect' : 'Protect'} sizer="Unprotect" />
                          </button>
                        </DemoDisabled>
                        <AdSieveVoteButtons pattern={pattern} variant="table" />
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {paginatedPatterns?.length === 0 && (
                <tr>
                  <td colSpan={12} className={tdEmpty}>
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
          pattern={openPattern ?? selectedPattern}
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
