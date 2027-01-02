import { useState, useMemo, useRef, useEffect, useCallback, useId } from 'react';
import { Pencil, Search, Trash2, X } from 'lucide-react';
import ActionToastStack from '../components/ActionToastStack';
import { useParams, Link, useNavigate, useLocation } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { getFeed, feedsQueryOptions, getEpisodes, refreshFeed, updateFeed, bulkEpisodeAction, BulkAction, UpdateFeedPayload, deleteFeed, setEpisodesPassthrough } from '../api/feeds';
import type { EpisodeSelection } from '../api/feeds';
import { isOneOffsFeed, type BulkActionResult } from '../api/types';
import { getErrorMessage, jobStateOf } from '../api/client';
import { isActionBlocked } from '../utils/processingStage';
import { applyEpisodeJobState } from '../utils/jobStateCache';
import { PendingRecutsBar } from './patterns/PendingRecutsBar';
import { useUiPref } from '../utils/uiPrefs';
import { useUrlParams } from '../hooks/useUrlParams';
import { SEARCH_DEBOUNCE_MS } from '../hooks/useDebouncedValue';
import { sortFeeds } from '../utils/feedSort';
import PrevNextLink from '../components/PrevNextLink';
import Artwork from '../components/Artwork';
import { feedArtworkSrc } from '../utils/artworkUrl';
import CopyButton from '../components/CopyButton';
import RemoteFeedQrButton from '../components/RemoteFeedQrButton';
import DropdownMenu from '../components/DropdownMenu';
import EpisodeList from '../components/EpisodeList';
import EpisodeRowActions from '../components/EpisodeRowActions';
import { useLlmEnabled } from '../hooks/useLlmEnabled';
import { fullReprocessTitle } from '../utils/reprocessMenu';
import { SkeletonPageHeader, SkeletonRows } from '../components/Skeleton';
import { Pagination } from '../components/Pagination';
import FeedTypeBadge from '../components/FeedTypeBadge';
import PodpingBadge from '../components/PodpingBadge';
import { DORMANT_TITLE, feedDisplayTitle, feedHasUpstream, deleteStopsProcessingMessage, refreshReasonText } from '../utils/feedTitle';
import FeedSettingsPanel from './feeds/FeedSettingsPanel';
import LocalFeedPanel from './feeds/LocalFeedPanel';
import YouTubeFeedPanel from './feeds/YouTubeFeedPanel';
import AddOneOffRow from './feeds/AddOneOffRow';
import { getYouTubeSettings } from '../api/youtube';
import { IS_DEMO } from '../demo/flag';
import { DEMO_WRITE_TOOLTIP } from '../demo/copy';
import FeedStatsCards from './feeds/FeedStatsCards';
import PodcastAdDistributionPanel from './feeds/PodcastAdDistributionPanel';
import RecentsFeedPanel from './feeds/RecentsFeedPanel';
import CueTemplatesPanel from './feeds/CueTemplatesPanel';
import { formatStorage } from './settings/settingsUtils';
import { followerLabel, formatDateTime, plural } from '../utils/format';
import { DIRECT_FEED_NOTE, feedCapabilities } from './feeds/processingMode';
import QueryError from '../components/QueryError';
import RichText from '../components/RichText';
import { Modal, ConfirmModal, dialogFooterBtn } from '../components/Modal';
import { btnBase, btnPrimary, btnSecondary, btnGhost, btnDestructive, btnPrimaryOutline, btnDestructiveOutline } from '../components/buttonStyles';
import { focusRing, inputBase, selectBase, textareaBase } from '../components/fieldStyles';
import { badgeBase, tint } from '../components/badgeStyles';
import PageTabs from '../components/PageTabs';
import { revealSection } from '../utils/revealSection';
import { pageTitle, cardTitle, sectionPad, heroCard, subCard } from '../components/pageStyles';
import { iconTarget, iconVisual } from '../components/rowActionStyles';
import { DemoDisabled } from '../components/DemoDisabled';

// Queued/skipped stats grid for the bulk-action result modal.
function ResultStatsGrid({ queued, skipped, queuedLabel }: {
  queued: number;
  skipped: number;
  queuedLabel: string;
}) {
  return (
    <div className="grid grid-cols-2 gap-4 text-center mb-4">
      <div className="p-3 rounded-lg bg-success/10">
        <p className="text-2xl font-bold text-success-on-tint">{queued}</p>
        <p className="text-xs text-muted-foreground">{queuedLabel}</p>
      </div>
      <div className="p-3 rounded-lg bg-warning/10">
        <p className="text-2xl font-bold text-warning-on-tint">{skipped}</p>
        <p className="text-xs text-muted-foreground">Skipped</p>
      </div>
    </div>
  );
}

const EPISODE_PARAM_DEFAULTS = {
  page: '1', size: '25', status: 'all', sort: 'published_at:desc', q: '',
};
const PAGE_SIZES = [25, 50, 100, 500];

type EpisodeParam = keyof typeof EPISODE_PARAM_DEFAULTS;

type FeedSection = 'episodes' | 'settings' | 'local' | 'youtube' | 'ads' | 'cues';
const SECTION_PARAM_DEFAULTS = { section: 'episodes' };
// Older #anchor links, from when these were stacked panels, still open their section.
const SECTION_HASHES: Record<string, FeedSection> = {
  'feed-episodes-section': 'episodes',
  'feed-settings-section': 'settings',
  'local-feed-section': 'local',
  'youtube-feed-section': 'youtube',
  'ad-distribution-section': 'ads',
  'audio-cues-section': 'cues',
};

// Page, filter, sort and search live in the URL so Back from an episode restores them.
function useEpisodeListParams() {
  const { read, readPage, write } = useUrlParams(EPISODE_PARAM_DEFAULTS);
  const size = Number(read('size'));
  const [sortBy, sortDir] = read('sort').split(':');
  return {
    page: readPage('page'),
    pageSize: PAGE_SIZES.includes(size) ? size : Number(EPISODE_PARAM_DEFAULTS.size),
    statusFilter: read('status'),
    episodeSearch: read('q'),
    sortBy,
    sortDir,
    writeParams: write,
  };
}

function FeedDetail() {
  const { slug } = useParams<{ slug: string }>();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [editing, setEditing] = useState<'title' | 'description' | null>(null);
  const [draft, setDraft] = useState('');

  // Pagination state
  const { page, pageSize, statusFilter, episodeSearch, sortBy, sortDir, writeParams } = useEpisodeListParams();
  const [searchInput, setSearchInput] = useState(episodeSearch);
  const selectionScope = JSON.stringify([slug, statusFilter, episodeSearch.trim()]);

  // Selection state
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [selectedScope, setSelectedScope] = useState(selectionScope);
  const [matchedSelection, setMatchedSelection] = useState<{
    scope: string; episodes: EpisodeSelection[]; truncated: boolean;
  } | null>(null);
  const [selectionRequest, setSelectionRequest] = useState<{ id: number; scope: string } | null>(null);
  const selectingMatches = selectionRequest?.scope === selectionScope;
  const selectionRequestRef = useRef(0);
  useEffect(() => {
    selectionRequestRef.current += 1;
    return () => { selectionRequestRef.current += 1; };
  }, [slug]);
  // Anchor row for shift-click range selection; reset wherever selection is.
  const [selectionAnchor, setSelectionAnchor] = useState<string | null>(null);
  const [showBulkDeleteConfirm, setShowBulkDeleteConfirm] = useState(false);
  // A bulk reprocess on a pass-through feed asks first: it runs the full pipeline on every selected episode.
  const [reprocessConfirm, setReprocessConfirm] = useState<BulkAction | null>(null);
  const llmEnabled = useLlmEnabled();
  // Feed deletion requires an explicit confirmation.
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [bulkResult, setBulkResult] = useState<BulkActionResult | null>(null);
  const [passthroughResult, setPassthroughResult] = useState<
    { enabled: boolean; updated: number; queued: number } | null
  >(null);
  const bulkDeleteTitleId = useId();
  const bulkResultTitleId = useId();
  const passthroughResultTitleId = useId();

  const [selectionFeedSlug, setSelectionFeedSlug] = useState(slug);
  if (selectionFeedSlug !== slug) {
    setSelectionFeedSlug(slug);
    setSelectedIds(new Set());
    setSelectedScope(selectionScope);
    setMatchedSelection(null);
    setSelectionRequest(null);
    setSelectionAnchor(null);
    setShowBulkDeleteConfirm(false);
    setSearchInput(episodeSearch);
  }

  // AddFeed's local-feed create flow passes a notice via router state (e.g. an artwork upload failure) since it
  // cannot set state on a page it is leaving. Surface it once through the same toast, then drop it from history
  // so back/refresh do not replay it.
  useEffect(() => {
    const notice = (location.state as { notice?: string } | null)?.notice;
    if (notice) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setActionError(notice);
      navigate(location.pathname, { replace: true, state: null });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.state]);

  const { data: feed, isLoading: feedLoading, error: feedError } = useQuery({
    queryKey: ['feed', slug],
    queryFn: () => getFeed(slug!),
    enabled: !!slug,
  });

  const isOneOffs = isOneOffsFeed(feed);
  const bulkDeleteRemovesEpisodes = feed?.bulkDeleteRemovesEpisodes === true;

  // Shares the ['youtubeSettings'] cache with YouTubeFeedPanel.
  const { data: youtubeGlobals, isPending: youtubeGlobalsPending } = useQuery({
    queryKey: ['youtubeSettings'],
    queryFn: getYouTubeSettings,
    enabled: isOneOffs,
  });

  // Prev/next nav across feeds (issue #417 follow-up). Reuse the dashboard's
  // cached list and its sort so adjacency matches the list the user clicked from.
  const { data: feeds } = useQuery({ ...feedsQueryOptions, select: (r) => r.feeds });
  const [feedSortBy] = useUiPref('dashboardSortBy');
  const { prevFeed, nextFeed } = useMemo(() => {
    if (!feeds || !slug) return { prevFeed: null, nextFeed: null };
    const ordered = sortFeeds(feeds, feedSortBy);
    const i = ordered.findIndex((f) => f.slug === slug);
    if (i === -1) return { prevFeed: null, nextFeed: null };
    return { prevFeed: ordered[i - 1] ?? null, nextFeed: ordered[i + 1] ?? null };
  }, [feeds, feedSortBy, slug]);
  const prevLabel = feedSortBy === 'recent' ? 'Newer' : 'Prev';
  const nextLabel = feedSortBy === 'recent' ? 'Older' : 'Next';

  const {
    data: episodesData,
    isLoading: episodesLoading,
    error: episodesError,
    refetch: refetchEpisodes,
    isFetching: episodesFetching,
  } = useQuery({
    queryKey: ['episodes', slug, page, pageSize, statusFilter, sortBy, sortDir, episodeSearch.trim()],
    queryFn: () => getEpisodes(slug!, {
      limit: pageSize,
      offset: (page - 1) * pageSize,
      status: statusFilter,
      sortBy,
      sortDir,
      search: episodeSearch.trim(),
    }),
    enabled: !!slug,
  });

  const episodes = episodesData?.episodes ?? [];
  const totalEpisodes = episodesData?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalEpisodes / pageSize));

  const selectionEpisodes = useMemo(() => {
    const rows = new Map<string, EpisodeSelection>();
    if (matchedSelection?.scope === selectionScope) {
      for (const episode of matchedSelection.episodes) rows.set(episode.id, episode);
    }
    for (const episode of episodesData?.episodes ?? []) rows.set(episode.id, episode);
    return [...rows.values()];
  }, [matchedSelection, selectionScope, episodesData]);
  const selectableIds = useMemo(
    () => new Set(selectionEpisodes.filter(ep => !isActionBlocked(ep.jobState, false)).map(ep => ep.id)),
    [selectionEpisodes],
  );
  const effectiveSelectedIds = useMemo(
    () => new Set(selectedScope === selectionScope
      ? [...selectedIds].filter(id => selectableIds.has(id)) : []),
    [selectedIds, selectableIds, selectedScope, selectionScope],
  );

  const clearSelection = useCallback(() => {
    selectionRequestRef.current += 1;
    setSelectedIds(new Set());
    setSelectedScope(selectionScope);
    setMatchedSelection(null);
    setSelectionRequest(null);
    setSelectionAnchor(null);
    setShowBulkDeleteConfirm(false);
  }, [selectionScope]);

  const selectAllMatches = async () => {
    const requestId = ++selectionRequestRef.current;
    setSelectionRequest({ id: requestId, scope: selectionScope });
    setActionError(null);
    try {
      const result = await getEpisodes(slug!, {
        status: statusFilter, search: episodeSearch.trim(), selection: true,
      });
      if (requestId !== selectionRequestRef.current) return;
      const matches = result.selection ?? result.episodes;
      setMatchedSelection({ scope: selectionScope, episodes: matches, truncated: result.truncated ?? false });
      setSelectedScope(selectionScope);
      setSelectedIds(new Set(matches.filter(ep => !isActionBlocked(ep.jobState, false)).map(ep => ep.id)));
      setSelectionAnchor(null);
    } catch (error) {
      if (requestId === selectionRequestRef.current) {
        setActionError(getErrorMessage(error, 'Could not select matching episodes.'));
      }
    } finally {
      setSelectionRequest(current => current?.id === requestId ? null : current);
    }
  };

  const refreshMutation = useMutation({
    mutationFn: (opts?: { force?: boolean }) => refreshFeed(slug!, opts),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
    },
    onError: (err) => setActionError(getErrorMessage(err, 'Could not refresh this feed.')),
  });

  const deleteMutation = useMutation({
    mutationFn: () => deleteFeed(slug!),
    onMutate: () => setActionError(null),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      if (result?.pending) {
        setDeleteConfirm(false);
        setActionError(result.message);
        return;
      }
      navigate('/');
    },
    onError: (err) => {
      setActionError(getErrorMessage(err, 'Could not delete this feed.'));
    },
  });

  const handleDeleteFeed = () => {
    setActionError(null);
    setDeleteConfirm(true);
  };

  const updateMutation = useMutation({
    mutationFn: (data: UpdateFeedPayload) => updateFeed(slug!, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      setEditing(null);
    },
    onError: (err) => setActionError(getErrorMessage(err, 'Could not save this feed.')),
  });

  const bulkMutation = useMutation({
    // Process accepts only rows the server can queue; other actions preserve
    // the full manual selection.
    mutationFn: ({ action }: { action: BulkAction }) =>
      bulkEpisodeAction(
        slug!,
        action === 'process'
          ? selectionEpisodes
              .filter(ep => effectiveSelectedIds.has(ep.id)
                && (ep.status === 'discovered' || ep.status === 'pending')
                && !ep.titleSkipped && !ep.descriptionSkipped && !ep.durationSkipped)
              .map(ep => ep.id)
          : Array.from(effectiveSelectedIds),
        action),
    onSuccess: (result: BulkActionResult, variables, context: { ids: string[] } | undefined) => {
      setBulkResult(result);
      const skippedIds = new Set(
        (result.skippedEpisodes ?? []).map((item) => item.episodeId));
      applyEpisodeJobState(
        queryClient, slug!, (context?.ids ?? []).filter(id => !skippedIds.has(id)),
        jobStateOf(result));
      if (skippedIds.size > 0) {
        setSelectedScope(selectionScope);
        setSelectedIds(skippedIds);
        setSelectionAnchor(null);
      } else {
        clearSelection();
      }
      if (variables.action === 'delete') {
        setShowBulkDeleteConfirm(false);
        if (bulkDeleteRemovesEpisodes) {
          queryClient.invalidateQueries({ queryKey: ['feeds'] });
        }
      }
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
    },
    onMutate: ({ action }: { action: BulkAction }): { ids: string[] } => ({
      ids: action === 'process'
        ? selectionEpisodes
            .filter(ep => effectiveSelectedIds.has(ep.id)
              && (ep.status === 'discovered' || ep.status === 'pending')
              && !ep.titleSkipped && !ep.descriptionSkipped && !ep.durationSkipped)
            .map(ep => ep.id)
        : Array.from(effectiveSelectedIds),
    }),
    onError: (err) => {
      setShowBulkDeleteConfirm(false);
      setActionError(getErrorMessage(err, 'Could not apply that action.'));
    },
  });

  const passthroughMutation = useMutation({
    mutationFn: ({ enabled }: { enabled: boolean }) =>
      setEpisodesPassthrough(slug!, Array.from(effectiveSelectedIds), enabled),
    onSuccess: (result, variables) => {
      setPassthroughResult({ enabled: variables.enabled, updated: result.updated, queued: result.queued });
      // The response reports one state for the batch, so it can only be
      // applied when every accepted episode shares it.
      const accepted = result.accepted ?? [];
      if (result.queued === 0 || result.queued === accepted.length) {
        applyEpisodeJobState(queryClient, slug!, accepted, jobStateOf(result));
      }
      clearSelection();
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
    },
    onError: (err) => setActionError(getErrorMessage(err, 'Could not update pass-through.')),
  });

  const startEditing = (field: 'title' | 'description') => {
    setDraft((field === 'title' ? feed?.titleOverride : feed?.descriptionOverride) || '');
    setEditing(field);
  };

  const saveEdit = () => {
    const value = draft.trim() || null;
    updateMutation.mutate(editing === 'title' ? { titleOverride: value } : { descriptionOverride: value });
  };

  const handleToggleSelect = (id: string, shiftKey: boolean) => {
    setSelectedScope(selectionScope);
    // Shift+click applies the anchor row's state to every selectable row between anchor and target (inclusive,
    // page order), skipping blocked rows. A plain click toggles one row and becomes the anchor.
    if (shiftKey && selectionAnchor && selectionAnchor !== id) {
      const order = episodes.map(ep => ep.id);
      const a = order.indexOf(selectionAnchor);
      const b = order.indexOf(id);
      if (a !== -1 && b !== -1) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        const select = selectedIds.has(selectionAnchor);
        setSelectedIds(() => {
          const next = new Set(effectiveSelectedIds);
          for (let i = lo; i <= hi; i++) {
            const rid = order[i];
            if (!selectableIds.has(rid)) continue;
            if (select) next.add(rid); else next.delete(rid);
          }
          return next;
        });
        setSelectionAnchor(id);
        return;
      }
    }
    setSelectedIds(() => {
      const next = new Set(effectiveSelectedIds);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    setSelectionAnchor(id);
  };

  const handleSelectAll = (checked: boolean) => {
    clearSelection();
    if (checked) {
      setSelectedIds(new Set(episodes.filter(ep => !isActionBlocked(ep.jobState, false)).map(ep => ep.id)));
    }
  };

  // Any filter change starts over on page 1 and drops the selection.
  const changeFilter = useCallback((changes: Partial<Record<EpisodeParam, string>>) => {
    clearSelection();
    writeParams({ ...changes, page: '1' });
  }, [clearSelection, writeParams]);

  // The typed text reaches the URL (and the query) once typing pauses.
  useEffect(() => {
    if (searchInput === episodeSearch) return;
    const timer = setTimeout(() => changeFilter({ q: searchInput }), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput, episodeSearch, changeFilter]);

  const handlePageChange = (newPage: number) => {
    writeParams({ page: String(newPage) });
    if (matchedSelection?.scope !== selectionScope) clearSelection();
  };

  // Bulk-action eligibility: count per-action so a mixed selection still
  // surfaces actionable buttons (backend skips ineligible rows).
  const selectedEpisodes = selectionEpisodes.filter(ep => effectiveSelectedIds.has(ep.id));
  const discoveredCount = selectedEpisodes.filter(ep => ep.status === 'discovered' && !ep.titleSkipped && !ep.descriptionSkipped && !ep.durationSkipped).length;
  const pendingCount = selectedEpisodes.filter(ep => ep.status === 'pending' && !ep.titleSkipped && !ep.descriptionSkipped && !ep.durationSkipped).length;
  const processedCount = selectedEpisodes.filter(ep =>
    ['completed', 'failed', 'permanently_failed', 'deferred', 'streamed'].includes(ep.status)
  ).length;
  const hasSelection = effectiveSelectedIds.size > 0;
  const { canProcess, isPassthrough } = feedCapabilities(feed);
  const followers = followerLabel(feed?.followerCount);
  const requestBulkReprocess = (action: BulkAction) => {
    if (isPassthrough) setReprocessConfirm(action);
    else bulkMutation.mutate({ action });
  };
  const selectionOverLimit = effectiveSelectedIds.size > 500;
  const selectionBusy = bulkMutation.isPending || passthroughMutation.isPending || selectionOverLimit;
  const selectionTruncated = matchedSelection?.scope === selectionScope && matchedSelection.truncated;
  // Keyed on jobState, not status: the run buttons key on jobState too, so the
  // note can never claim a selection is busy while those buttons stay live.
  const runningSelectedCount = selectionEpisodes.filter(
    (ep) => selectedIds.has(ep.id) && isActionBlocked(ep.jobState, false),
  ).length;
  const selectionNote = selectionTruncated
    ? 'More than 500 episodes matched. Narrow the search or select 500 or fewer.'
    : selectionOverLimit
    ? 'Select 500 episodes or fewer.'
    : runningSelectedCount > 0
    ? `Skipping ${runningSelectedCount} already running.`
    : discoveredCount + pendingCount + processedCount > 0
      ? null
      : 'No run actions apply to this selection.';
  const isRecents = feed?.feedType === 'recents';
  const feedType = feed?.feedType;
  const sections = useMemo(() => [
    { value: 'episodes', label: 'Episodes' },
    { value: 'settings', label: 'Feed settings' },
    ...(feedType === 'local' ? [{ value: 'local', label: 'Local audio' }] : []),
    ...(feedType === 'youtube' ? [{ value: 'youtube', label: 'YouTube' }] : []),
    { value: 'ads', label: 'Ad distribution' },
    { value: 'cues', label: 'Audio cues' },
  ] as { value: FeedSection; label: string }[], [feedType]);
  const { readOneOf, write: writeSection } = useUrlParams(SECTION_PARAM_DEFAULTS);
  const sectionValues = sections.map((section) => section.value);
  const hashSection = SECTION_HASHES[decodeURIComponent(location.hash.slice(1))];
  const activeSection: FeedSection = isRecents ? 'episodes'
    : sectionValues.includes(hashSection) ? hashSection : readOneOf('section', sectionValues, 'episodes');
  // A section mounts on first visit and then stays mounted (hidden), so unsaved edits survive a tab switch.
  const [mountedSections, setMountedSections] = useState<ReadonlySet<string>>(new Set());
  const mountKey = (section: FeedSection) => `${slug}:${section}`;
  if (!mountedSections.has(mountKey(activeSection))) {
    setMountedSections(new Set([...mountedSections, mountKey(activeSection)]));
  }
  const deepLinked = !!feed && sectionValues.includes(hashSection);
  useEffect(() => {
    if (!deepLinked) return;
    const nav = document.getElementById('feed-sections-nav');
    if (!nav) return;
    return revealSection(nav, document.getElementById(`feed-sections-tab-${hashSection}`));
  }, [deepLinked, hashSection, location.key]);
  const stopsProcessingMessage = deleteStopsProcessingMessage(feed?.statusCounts?.processing ?? 0);

  if (feedLoading) {
    return (
      <div>
        <SkeletonPageHeader />
        <SkeletonRows count={6} />
      </div>
    );
  }

  if (feedError || !feed) {
    return (
      <div className="text-center py-12">
        <p className="text-destructive">Could not load this feed.</p>
        <Link to="/" className={`text-primary hover:underline mt-2 inline-block ${focusRing}`}>
          Back to feeds
        </Link>
      </div>
    );
  }

  // Hover feedback only when the artwork is actually a link (#521).
  const feedArtwork = (
    <Artwork
      src={feedArtworkSrc(slug!, feed.artworkUrl)}
      alt={feed.title}
      className={`w-full h-full object-cover rounded-lg${
        feed.websiteUrl ? ' hover:opacity-90 transition-opacity' : ''}`}
    />
  );

  const saveCancelButtons = (
    <>
      <DemoDisabled>
        <button
          onClick={saveEdit}
          disabled={updateMutation.isPending}
          className={`${btnBase} ${btnPrimary}`}
        >
          {updateMutation.isPending ? 'Saving...' : 'Save'}
        </button>
      </DemoDisabled>
      <button
        onClick={() => setEditing(null)}
        className={`${btnBase} ${btnSecondary}`}
      >
        Cancel
      </button>
    </>
  );

  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-4">
        <Link to="/" className={`text-primary hover:underline inline-block ${focusRing}`}>
          Back to feeds
        </Link>
        {feeds && feeds.length > 1 && (
          <nav className="flex items-center gap-1.5" aria-label="Adjacent feeds">
            <PrevNextLink
              side="prev"
              label={prevLabel}
              to={prevFeed ? `/feeds/${prevFeed.slug}` : null}
              title={prevFeed ? `${prevLabel} feed: ${feedDisplayTitle(prevFeed)}` : `No ${prevLabel.toLowerCase()} feed`}
            />
            <PrevNextLink
              side="next"
              label={nextLabel}
              to={nextFeed ? `/feeds/${nextFeed.slug}` : null}
              title={nextFeed ? `${nextLabel} feed: ${feedDisplayTitle(nextFeed)}` : `No ${nextLabel.toLowerCase()} feed`}
            />
          </nav>
        )}
      </div>

      <div className={`${heroCard} p-4 sm:${sectionPad} mb-6`}>
        <div className="flex items-start gap-4 sm:gap-6">
          <div className="w-16 h-16 sm:w-32 sm:h-32 shrink-0">
            {feed.websiteUrl ? (
              <a
                href={feed.websiteUrl}
                target="_blank"
                rel="noopener noreferrer"
                title={`Open the ${feed.title} website`}
                className={`block w-full h-full rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${focusRing}`}
              >
                {feedArtwork}
              </a>
            ) : feedArtwork}
          </div>
          <div className="flex-1 min-w-0">
            {editing === 'title' ? (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') saveEdit();
                      if (e.key === 'Escape') setEditing(null);
                    }}
                    placeholder={feed.title}
                    maxLength={500}
                    autoFocus
                    className={`${inputBase} flex-1 min-w-0`}
                    aria-label="Feed title"
                  />
                  {saveCancelButtons}
                </div>
                <p className="text-xs text-muted-foreground">
                  Shown to subscribers in podcast apps. Leave blank to use the source title
                  {!feed.titleOverride && ` ("${feed.title}")`}.
                </p>
              </div>
            ) : (
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1 flex flex-wrap gap-x-2 sm:contents">
                  <h1 className={`${pageTitle} max-sm:basis-full`}>
                    {feedDisplayTitle(feed)}
                  </h1>
                  <FeedTypeBadge feedType={feed.feedType} className="mt-1.5" />
                  {feed.titleOverride && (
                    <span className={`${badgeBase} mt-1.5 shrink-0 ${tint.blue}`}>
                      Custom
                    </span>
                  )}
                </div>
                <button
                  onClick={() => startEditing('title')}
                  aria-label="Edit feed title"
                  title="Edit feed title"
                  className={`${iconTarget} sm:mt-1.5`}
                >
                  <span className={`${iconVisual} ${btnGhost}`}>
                    <Pencil aria-hidden="true" className="w-4 h-4" />
                  </span>
                </button>
              </div>
            )}
            {feed.feedType === 'recents' ? (
              feed.description && (
                <RichText html={feed.description} className="text-muted-foreground mt-2 block wrap-break-word" />
              )
            ) : editing === 'description' ? (
              <div className="mt-2 space-y-1.5">
                <textarea
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') setEditing(null);
                  }}
                  placeholder={feed.description || ''}
                  maxLength={10000}
                  rows={5}
                  autoFocus
                  className={`${textareaBase} w-full`}
                  aria-label="Feed description override"
                />
                <div className="flex flex-wrap items-center gap-2">
                  {saveCancelButtons}
                  {feed.descriptionOverride && (
                    <DemoDisabled>
                      <button
                        onClick={() => updateMutation.mutate({ descriptionOverride: null })}
                        disabled={updateMutation.isPending}
                        className={`${btnBase} ${btnSecondary}`}
                      >
                        Reset to source
                      </button>
                    </DemoDisabled>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">
                  Shown to subscribers in podcast apps. Leave blank to use the source description.
                </p>
              </div>
            ) : (
              <div className="mt-2 flex items-start gap-2">
                <div className="flex-1 min-w-0">
                  {(feed.descriptionOverride || feed.description) && (
                    <RichText
                      html={feed.descriptionOverride || feed.description || ''}
                      className={`text-muted-foreground block wrap-break-word${feed.descriptionOverride ? ' whitespace-pre-line' : ''}`}
                    />
                  )}
                  {feed.descriptionOverride && (
                    <span className={`${badgeBase} mt-1.5 ${tint.blue}`}>Custom</span>
                  )}
                </div>
                <button
                  onClick={() => startEditing('description')}
                  aria-label="Edit feed description"
                  title="Edit feed description"
                  className={iconTarget}
                >
                  <span className={`${iconVisual} ${btnGhost}`}>
                    <Pencil aria-hidden="true" className="w-4 h-4" />
                  </span>
                </button>
              </div>
            )}
            {!canProcess && <p className="mt-4 text-sm text-muted-foreground">{DIRECT_FEED_NOTE}</p>}
            <div className="mt-4 flex flex-wrap gap-4 text-sm text-muted-foreground">
              <span>{feed.episodeCount} episodes</span>
              {followers && <span>{followers}</span>}
              {feed.lastRefreshed && (
                <span>Updated {formatDateTime(feed.lastRefreshed)}</span>
              )}
              {feedHasUpstream(feed) && feed.nextRefreshAt && (
                <span>
                  Next check {formatDateTime(feed.nextRefreshAt)}
                  {refreshReasonText(feed.refreshIntervalReason) && `, ${refreshReasonText(feed.refreshIntervalReason)}`}
                </span>
              )}
              <PodpingBadge
                coverage={feed.podpingCoverage}
                lastPodpingAt={feed.lastPodpingAt}
              />
              {feedHasUpstream(feed) && feed.lastRefreshError && (
                <details className="text-warning">
                  <summary className="cursor-pointer">
                    Refresh failing since {formatDateTime(feed.lastRefreshErrorAt ?? null)}
                  </summary>
                  <p className="mt-1 break-words text-xs">{feed.lastRefreshError}</p>
                </details>
              )}
              {feed.dormant && (
                <span className="text-foreground" title={DORMANT_TITLE}>
                  {feed.lastFeedRequestAt
                    ? `Dormant: not fetched since ${formatDateTime(feed.lastFeedRequestAt)}`
                    : 'Dormant: never fetched'}
                </span>
              )}
            </div>
          </div>
        </div>

        <div className="mt-6 pt-4 grid grid-cols-2 sm:flex sm:flex-wrap gap-2 sm:gap-4 items-center sm:justify-between">
          <div className={`flex items-center gap-2 min-w-0 shrink-0 sm:shrink ${feedHasUpstream(feed) || feed.remoteFeedUrl ? 'max-sm:col-span-2' : ''}`}>
            <span className="hidden sm:inline text-sm text-muted-foreground shrink-0">Feed URL</span>
            <code className="hidden sm:block text-sm bg-secondary px-2 py-1 rounded truncate min-w-0">
              {feed.feedUrl}
            </code>
            {/* Not hideLabelOnMobile: its baseClass adds sm:px-2 and h-8, which
                beat this call site's desktop padding because Tailwind orders
                same-utility conflicts by scale, not by source order. */}
            <CopyButton
              text={feed.feedUrl}
              remoteText={feed.remoteFeedUrl}
              menuClassName="min-w-0 max-sm:flex-1"
              label="Copy feed URL"
              className={`shrink-0 max-sm:w-full justify-center px-2.5 py-2 sm:px-0 sm:py-0 sm:p-1.5 gap-1.5 sm:gap-2 ${btnSecondary} sm:bg-transparent sm:text-muted-foreground sm:hover:bg-accent`}
              copiedClassName="text-success-on-tint bg-success/10 sm:bg-transparent sm:text-success"
              labelClassName="text-xs sm:text-sm whitespace-nowrap"
            />
            <RemoteFeedQrButton
              feed={feed}
              variant="secondary"
              className="sm:bg-transparent sm:text-muted-foreground sm:hover:bg-accent sm:h-auto sm:w-auto sm:p-1.5"
            />
          </div>
          {/* Below sm: a 2-column grid, Copy feed URL spans both when Refresh feed or QR is present; from sm it wraps. */}
          <div className="contents sm:flex sm:flex-none sm:flex-wrap sm:justify-end sm:gap-2">
            {feedHasUpstream(feed) && (
              <DropdownMenu
                triggerLabel={refreshMutation.isPending ? 'Refreshing...' : 'Refresh feed'}
                triggerClassName={`${btnBase} ${btnPrimaryOutline} w-full sm:w-auto`}
                disabled={refreshMutation.isPending}
                title="Refresh feed"
                items={[
                  {
                    title: 'Refresh',
                    subtitle: 'Check for new episodes',
                    onClick: () => refreshMutation.mutate(undefined),
                  },
                  {
                    title: 'Force refresh',
                    subtitle: 'Bypass cache',
                    onClick: () => refreshMutation.mutate({ force: true }),
                  },
                ]}
              />
            )}
            {/* Same button and confirm flow as the dashboard's feed cards. */}
            <div className={!feedHasUpstream(feed) && feed.remoteFeedUrl ? 'max-sm:col-span-2' : 'contents'}>
              <DemoDisabled>
                <button
                  onClick={handleDeleteFeed}
                  disabled={deleteMutation.isPending}
                  className={`${btnBase} ${btnDestructiveOutline} shrink-0 max-sm:w-full`}
                  title="Delete feed"
                  aria-label="Delete feed"
                >
                  <Trash2 className="w-4 h-4 sm:hidden" aria-hidden="true" />
                  Delete
                </button>
              </DemoDisabled>
            </div>
          </div>
        </div>
      </div>

      {refreshMutation.isPending && <p role="status" className="mb-4 text-sm text-muted-foreground">Refreshing feed...</p>}

      {slug && !isRecents && <FeedStatsCards feed={feed} slug={slug} />}

      {slug && isRecents && <RecentsFeedPanel feed={feed} slug={slug} />}

      {slug && !isRecents && (
        <div id="feed-sections-nav" className="scroll-mt-[calc(var(--status-bar-height,0px)+5rem)]">
          <PageTabs id="feed-sections" label="Feed sections" variant="pills" tabs={sections.map((section) =>
            section.value === 'episodes' ? { ...section, count: feed.episodeCount } : section)}
            active={activeSection} onChange={(value) => writeSection({ section: value })} />
        </div>
      )}

      <div {...(isRecents ? {} : { role: 'tabpanel', id: 'feed-sections-panel-episodes', 'aria-labelledby': 'feed-sections-tab-episodes' })}
        hidden={activeSection !== 'episodes'}>
        {/* Decisions made on this feed's episodes, not yet in the audio. */}
        {slug && !isRecents && <PendingRecutsBar slug={slug} />}

        {isOneOffs && slug && (
          <div className={`${subCard} p-3 sm:p-4 mb-4`}>
            <AddOneOffRow slug={slug} youtubeOff={youtubeGlobals?.enabled === false} pending={youtubeGlobalsPending} title={IS_DEMO ? DEMO_WRITE_TOOLTIP : undefined} />
          </div>
        )}

        {/* Episodes header with status filter */}
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4 sm:justify-end">
          <h2 className="sr-only">
            Episodes{totalEpisodes > 0 && ` (${totalEpisodes})`}
          </h2>
          {/* The pair shares one row and shrinks to fit rather than stacking:
              wrapping put each select on its own line at ordinary phone widths. */}
          {!isRecents && (
          <div className="flex items-center gap-2 min-w-0 w-full sm:w-auto">
            <select
              aria-label="Filter episodes by status"
              value={statusFilter}
              onChange={(e) => changeFilter({ status: e.target.value })}
              className={`flex-1 min-w-0 sm:flex-none ${selectBase}`}
            >
              <option value="all">All statuses</option>
              <option value="discovered">Discovered</option>
              <option value="filtered">Filtered</option>
              <option value="pending">Pending</option>
              <option value="processing">Processing</option>
              <option value="processed">Completed</option>
              <option value="failed">Failed</option>
              <option value="permanently_failed">Permanently failed</option>
              <option value="deferred">Queued (offline)</option>
              <option value="streamed">Streamed</option>
            </select>
            <select
              aria-label="Sort episodes"
              value={`${sortBy}:${sortDir}`}
              onChange={(e) => changeFilter({ sort: e.target.value })}
              className={`flex-1 min-w-0 sm:flex-none ${selectBase}`}
            >
              <option value="published_at:desc">Newest first</option>
              <option value="published_at:asc">Oldest first</option>
              <option value="episode_number:desc">Episode # (high to low)</option>
              <option value="episode_number:asc">Episode # (low to high)</option>
            </select>
          </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 mb-4">
          <div className="relative flex-1 min-w-0">
            <Search aria-hidden="true" className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground pointer-events-none" />
            <input
              type="search"
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="Search episode titles..."
              aria-label="Search episode titles"
              className={`${inputBase} w-full pl-9 ${searchInput ? 'pr-9' : ''}`}
            />
            {searchInput && (
              <button
                type="button"
                onClick={() => {
                  setSearchInput('');
                  changeFilter({ q: '' });
                }}
                aria-label="Clear episode search"
                className={`absolute right-1.5 top-1/2 -translate-y-1/2 inline-flex items-center justify-center p-1.5 rounded text-muted-foreground hover:text-foreground touch-manipulation ${focusRing}`}
              >
                <X aria-hidden="true" className="w-4 h-4" />
              </button>
            )}
          </div>
          {!isRecents && (statusFilter !== 'all' || searchInput.trim() !== '' || episodeSearch.trim() !== '') && (
            <button
              type="button"
              onClick={() => {
                setSearchInput('');
                changeFilter({ status: 'all', q: '' });
              }}
              className={`${btnBase} ${btnSecondary}`}
            >
              Clear filters
            </button>
          )}
          {!isRecents && totalEpisodes > 0 && (
            <button
              type="button"
              onClick={selectAllMatches}
              disabled={episodesLoading || selectingMatches || bulkMutation.isPending || passthroughMutation.isPending}
              className={`${btnBase} ${btnSecondary}`}
            >
              {selectingMatches ? 'Selecting...' : `Select all ${totalEpisodes} matches`}
            </button>
          )}
        </div>

        {/* Bulk action toolbar */}
        {hasSelection && (
          <div className="mb-4 p-4 bg-card rounded-lg border border-primary/40 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-medium text-foreground">
                {effectiveSelectedIds.size} {effectiveSelectedIds.size === 1 ? 'episode' : 'episodes'} selected
              </span>
              <button
                type="button"
                onClick={clearSelection}
                className={`touch-target text-sm text-primary hover:underline rounded ${focusRing}`}
              >
                Clear selection
              </button>
            </div>
            <div className="grid grid-cols-2 sm:flex sm:flex-wrap items-center gap-2">
              {canProcess && (
                <>
                  {discoveredCount + pendingCount > 0 && (
                    <button
                      onClick={() => bulkMutation.mutate({ action: 'process' })}
                      disabled={selectionBusy}
                      className={`${btnBase} ${btnPrimary} col-span-2 sm:col-auto`}
                    >
                      {bulkMutation.isPending ? 'Processing...' : `Process now (${discoveredCount + pendingCount})`}
                    </button>
                  )}
                  {processedCount > 0 && (
                    <DropdownMenu
                      triggerLabel={`Reprocess (${processedCount})`}
                      triggerClassName={`${btnBase} ${btnPrimary} w-full sm:w-auto`}
                      disabled={selectionBusy}
                      items={[
                        { title: 'Reprocess', onClick: () => requestBulkReprocess('reprocess') },
                        { title: fullReprocessTitle(feedType, llmEnabled), onClick: () => requestBulkReprocess('reprocess_full') },
                        {
                          title: 'Re-detect ads',
                          subtitle: 'Uses existing transcripts',
                          tooltip: 'Re-detect ads using existing transcripts (skips re-transcription)',
                          onClick: () => requestBulkReprocess('reprocess_llm'),
                        },
                      ]}
                    />
                  )}
                  {/* Pass-through applies regardless of episode status; only actively
                      processing rows are excluded from selection in the first place. */}
                  <DropdownMenu
                    triggerLabel={`Pass-through (${effectiveSelectedIds.size})`}
                    triggerClassName={`${btnBase} ${btnSecondary} w-full sm:w-auto`}
                    disabled={selectionBusy}
                    items={[
                      {
                        title: 'Set pass-through',
                        subtitle: 'Serve these episodes unmodified',
                        tooltip: 'Serve these episodes unmodified, with no ad processing',
                        onClick: () => passthroughMutation.mutate({ enabled: true }),
                      },
                      {
                        title: 'Clear pass-through',
                        subtitle: 'Resume normal ad processing',
                        tooltip: 'Resume normal ad processing for these episodes',
                        onClick: () => passthroughMutation.mutate({ enabled: false }),
                      },
                    ]}
                  />
                </>
              )}
            </div>
            {(bulkDeleteRemovesEpisodes ? effectiveSelectedIds.size > 0 : processedCount > 0) && (
              <button
                onClick={() => setShowBulkDeleteConfirm(true)}
                disabled={selectionBusy}
                className={`${btnBase} ${btnDestructiveOutline} w-full sm:w-auto`}
              >
                Delete selected ({bulkDeleteRemovesEpisodes ? effectiveSelectedIds.size : processedCount})
              </button>
            )}
            {selectionNote && <p className="text-xs text-muted-foreground">{selectionNote}</p>}
          </div>
        )}

        {episodesLoading ? (
          <SkeletonRows count={6} />
        ) : episodesError && !episodesData ? (
          <QueryError
            title="Could not load episodes."
            onRetry={() => refetchEpisodes()}
            retrying={episodesFetching}
          />
        ) : (
          <EpisodeList
            episodes={episodes}
            feedSlug={slug!}
            feedArtworkUrl={feed.artworkUrl}
            selectedIds={isRecents ? undefined : effectiveSelectedIds}
            onToggle={isRecents ? undefined : handleToggleSelect}
            onSelectAll={isRecents ? undefined : handleSelectAll}
            showAuthor={isOneOffs}
            renderActions={isRecents ? undefined : (ep) => (
              <EpisodeRowActions
                feedSlug={slug!}
                episodeId={ep.id}
                status={ep.status}
                jobState={ep.jobState}
                hasBeenProcessed={ep.hasBeenProcessed}
                transcriptAvailable={ep.transcriptAvailable}
                feedType={feed.feedType}
                processingMode={feed.processingMode}
                hardDelete={feed.ownsEpisodeRows === true && feed.feedType !== 'local'}
              />
            )}
          />
        )}

        {/* Pagination controls (shared Pagination renders nothing at 1 page) */}
        <Pagination
          page={page}
          totalPages={totalPages}
          total={totalEpisodes}
          onPage={handlePageChange}
          footer={(
            <label className="flex items-center gap-2 text-sm text-muted-foreground">
              Per page
              <select
                value={pageSize}
                onChange={(e) => changeFilter({ size: e.target.value })}
                className={`${selectBase} w-auto`}
              >
                {PAGE_SIZES.map(size => <option key={size} value={size}>{size}</option>)}
              </select>
            </label>
          )}
        />
      </div>

      {slug && !isRecents && ([
        ['settings', <FeedSettingsPanel key={slug} feed={feed} slug={slug} />],
        ['local', feed.feedType === 'local' && <LocalFeedPanel feed={feed} slug={slug} />],
        ['youtube', feed.feedType === 'youtube' && <YouTubeFeedPanel key={`youtube-${slug}`} feed={feed} slug={slug} />],
        ['ads', <PodcastAdDistributionPanel slug={slug} />],
        ['cues', <CueTemplatesPanel slug={slug} />],
      ] as const).map(([section, panel]) => panel && (
        <div key={section} role="tabpanel" id={`feed-sections-panel-${section}`}
          aria-labelledby={`feed-sections-tab-${section}`} hidden={activeSection !== section}>
          {/* The chart cannot measure a hidden container, so it unmounts; the others hold form state. */}
          {(section === 'ads' ? activeSection === section : mountedSections.has(mountKey(section))) && panel}
        </div>
      ))}

      {reprocessConfirm && (
        <ConfirmModal
          title={`Process ${effectiveSelectedIds.size} episode${effectiveSelectedIds.size > 1 ? 's' : ''}?`}
          confirmLabel="Process" busyLabel="Processing..." destructive={false} pending={bulkMutation.isPending}
          onCancel={() => setReprocessConfirm(null)}
          onConfirm={() => bulkMutation.mutate({ action: reprocessConfirm }, { onSettled: () => setReprocessConfirm(null) })}
        >
          <p>
            This feed is pass-through. Each episode will be processed instead.
          </p>
        </ConfirmModal>
      )}

      {showBulkDeleteConfirm && (
        <Modal
          ariaLabelledBy={bulkDeleteTitleId}
          onClose={() => setShowBulkDeleteConfirm(false)}
          closeDisabled={bulkMutation.isPending}
          closeOnEscape={!bulkMutation.isPending}
          panelClassName="max-w-md w-full"
          header={(
            <h2 id={bulkDeleteTitleId} className={cardTitle}>
              Delete {effectiveSelectedIds.size} episode{effectiveSelectedIds.size > 1 ? 's' : ''}?
            </h2>
          )}
          footer={(
            <>
              <button
                type="button"
                onClick={() => setShowBulkDeleteConfirm(false)}
                disabled={bulkMutation.isPending}
                className={`${dialogFooterBtn} ${btnSecondary} max-sm:flex-1`}
              >
                Cancel
              </button>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => bulkMutation.mutate({ action: 'delete' })}
                  disabled={bulkMutation.isPending || passthroughMutation.isPending || selectionOverLimit}
                  className={`${dialogFooterBtn} ${btnDestructive} max-sm:flex-1`}
                >
                  {bulkMutation.isPending
                    ? 'Deleting...'
                    : `Delete ${effectiveSelectedIds.size} episode${effectiveSelectedIds.size > 1 ? 's' : ''}`}
                </button>
              </DemoDisabled>
            </>
          )}
        >
          <p className="p-4 text-sm text-muted-foreground">
            {bulkDeleteRemovesEpisodes
              ? 'Removes the selected episodes and their audio, transcript and markers from this feed.'
              : 'Deletes processed audio and resets the selected episodes to Discovered. Records and history are kept.'}
          </p>
        </Modal>
      )}

      {bulkResult && (
        <Modal
          ariaLabelledBy={bulkResultTitleId}
          onClose={() => setBulkResult(null)}
          panelClassName="max-w-md w-full"
          header={(
            <h2 id={bulkResultTitleId} className={cardTitle}>Bulk action complete</h2>
          )}
          footer={(
            <button type="button" onClick={() => setBulkResult(null)} className={`${dialogFooterBtn} ${btnPrimary}`}>
              Close
            </button>
          )}
        >
          <div className="p-4">
            <ResultStatsGrid queued={bulkResult.queued} skipped={bulkResult.skipped} queuedLabel="Actioned" />
            {bulkResult.freedMb > 0 && (
              <p className="text-sm text-muted-foreground mb-4">
                Freed {formatStorage(bulkResult.freedMb)} of disk space.
              </p>
            )}
            {bulkResult.errors.length > 0 && (
              <div role="alert" className="mb-4 p-3 rounded-lg bg-destructive/10 text-destructive-on-tint space-y-1">
                <p className="text-sm font-medium">{plural(bulkResult.errors.length, 'error')}</p>
                {bulkResult.errors.slice(0, 3).map((msg, i) => (
                  <p key={i} className="text-xs break-words">{msg}</p>
                ))}
                {bulkResult.errors.length > 3 && (
                  <p className="text-xs">+{bulkResult.errors.length - 3} more</p>
                )}
              </div>
            )}
            {bulkResult.skippedEpisodes?.some(item => item.reason === 'Already queued' || item.reason === 'Already processing') && (
              <p className="text-sm text-muted-foreground">
                Episodes already queued or processing were skipped.
              </p>
            )}
            {bulkResult.skippedEpisodes?.some(item => item.reason === 'Deleting when processing stops') && (
              <p className="text-sm text-muted-foreground">
                Episodes still processing will be deleted when their jobs stop.
              </p>
            )}
          </div>
        </Modal>
      )}

      {passthroughResult && (
        <Modal
          ariaLabelledBy={passthroughResultTitleId}
          onClose={() => setPassthroughResult(null)}
          panelClassName="max-w-md w-full"
          header={(
            <h2 id={passthroughResultTitleId} className={cardTitle}>
              {passthroughResult.enabled ? 'Pass-through set' : 'Pass-through cleared'}
            </h2>
          )}
          footer={(
            <button type="button" onClick={() => setPassthroughResult(null)} className={`${dialogFooterBtn} ${btnPrimary}`}>
              Close
            </button>
          )}
        >
          <p className="p-4 text-sm text-muted-foreground">
            {passthroughResult.updated} episode{passthroughResult.updated === 1 ? '' : 's'} updated.
            {passthroughResult.enabled && passthroughResult.queued > 0
              ? ` ${passthroughResult.queued} queued to run pass-through.` : ''}
          </p>
        </Modal>
      )}
      {actionError && !deleteConfirm && (
        <ActionToastStack error={actionError} onDismissError={() => setActionError(null)} />
      )}
      {deleteConfirm && (
        <ConfirmModal title={`Delete ${feed?.title || slug}?`} confirmLabel="Delete feed" pending={deleteMutation.isPending}
          onCancel={() => { setDeleteConfirm(false); setActionError(null); }} onConfirm={() => deleteMutation.mutate()}>
          <p>This removes the feed and its downloaded files.</p>
          {actionError && <p role="alert" className="text-destructive">{actionError}</p>}
          {stopsProcessingMessage && (
            <p className="text-sm text-warning mt-1">{stopsProcessingMessage}</p>
          )}
          {feed?.feedType === 'local' && (
            <p className="text-sm text-warning mt-1">
              This is a local feed: the imported originals are the only copy and will be deleted.
            </p>
          )}
          {isRecents && (
            <p className="text-sm text-muted-foreground mt-1">
              Only the combined feed is removed; the source feeds and episodes stay.
            </p>
          )}
        </ConfirmModal>
      )}

    </div>
  );
}

export default FeedDetail;
