import { useMemo, useState } from 'react';
import { useUrlParams, useUrlSearch, useUrlSort } from '../hooks/useUrlParams';
import QueryError from '../components/QueryError';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getSponsors, deleteSponsor } from '../api/sponsors';
import { getNetworkSponsors, NETWORK_SPONSORS_KEY } from '../api/communityNetwork';
import { Sponsor } from '../api/types';
import { Badge } from '../components/Badge';
import { NetworkStatusNote } from '../components/NetworkStatusNote';
import SponsorEditModal from '../components/SponsorEditModal';
import { ConfirmModal } from '../components/Modal';
import { SegmentCategoryBadge } from '../components/SegmentCategoryBadge';
import { Skeleton, SkeletonRows } from '../components/Skeleton';
import { Pagination } from '../components/Pagination';
import { tableBody, tableCard, tableHead, tableRow, td, tdEmpty, tdMuted, th, thBase, rowCard, cardGrid } from '../components/tableStyles';
import { SortHeader } from '../components/SortHeader';
import SortControls from '../components/SortControls';
import { formatDate, plural } from '../utils/format';
import { sponsorNameMatch } from '../utils/sponsorSearch';
import Checkbox from '../components/Checkbox';
import { Plus } from 'lucide-react';
import { ActiveBadge } from '../components/ActiveBadge';
import { btnBase, btnPrimary, btnOutline, btnDestructiveOutline } from '../components/buttonStyles';
import { DemoDisabled } from '../components/DemoDisabled';
import { focusRing, inputBase, selectBase, filterLabel, filterControl } from '../components/fieldStyles';
import { tableActionBtn } from '../components/rowActionStyles';

type SortField = 'name' | 'category' | 'pattern_count' | 'created_at' | 'last_matched_at';
const SORT_FIELDS: SortField[] = ['name', 'category', 'pattern_count', 'created_at', 'last_matched_at'];

// Page, filters, search and sort live in the URL so Back and reload return to the same place.
const SPONSOR_PARAM_DEFAULTS = { page: '1', inactive: '', source: 'local' };

type SourceFilter = 'all' | 'local' | 'adsieve';
const SOURCE_FILTERS: readonly SourceFilter[] = ['all', 'local', 'adsieve'];
const SOURCE_LABELS: Record<SourceFilter, string> = { all: 'All', local: 'Local', adsieve: 'AdSieve' };

// One shape for both kinds so a card and a table row each have a single renderer; `local` is set only for editable rows.
interface RowView {
  key: string;
  name: string;
  aliases: string[];
  category: string | null;
  segmentCategory: Sponsor['segment_category'];
  patterns: number;
  createdAt: string | null;
  lastMatchedAt: string | null;
  local: Sponsor | null;
  onNetwork: boolean;
}

function sortValue(row: RowView, field: SortField): string | number | null {
  switch (field) {
    case 'name': return row.name;
    case 'category': return row.category;
    case 'pattern_count': return row.patterns;
    case 'created_at': return row.createdAt;
    default: return row.lastMatchedAt;
  }
}

function rowMatches(row: RowView, search: string): boolean {
  const q = search.toLowerCase();
  return sponsorNameMatch(row.name, q) !== null
    || row.aliases.some((a) => sponsorNameMatch(a, q) !== null)
    || (row.local !== null && (row.category ?? '').toLowerCase().includes(q));
}

const ADSIEVE_ONLY_TITLE = 'On the AdSieve network. Read only here.';
const ALSO_ON_ADSIEVE_TITLE = 'AdSieve lists this sponsor too';

export function SponsorsSection() {
  const queryClient = useQueryClient();
  const { read, readOneOf, readPage, write } = useUrlParams(SPONSOR_PARAM_DEFAULTS, { resetKey: 'page' });
  const showInactive = read('inactive') === '1';
  const source = readOneOf('source', SOURCE_FILTERS, 'local');
  const needLocal = source !== 'adsieve';
  const needNetwork = source !== 'local';
  const [searchInput, setSearchInput, search] = useUrlSearch();
  const { sortBy: sortField, sortDirection, onSort: handleSort } = useUrlSort(SORT_FIELDS, 'name', 'asc');
  const [editing, setEditing] = useState<Sponsor | null | undefined>(undefined); // undefined = closed, null = new
  const [deleteTarget, setDeleteTarget] = useState<Sponsor | null>(null);
  const limit = 20;

  const { data: sponsors, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['sponsors', showInactive],
    queryFn: () => getSponsors(showInactive),
    enabled: needLocal,
  });

  const network = useQuery({ queryKey: NETWORK_SPONSORS_KEY, queryFn: getNetworkSponsors, enabled: needNetwork });
  // off: Local filter; error: no list to show; note: the server answered with a status other than ok.
  let networkState: 'off' | 'loading' | 'error' | 'note' | 'ok' = 'error';
  if (!needNetwork) networkState = 'off';
  else if (network.isLoading) networkState = 'loading';
  else if (network.data) networkState = network.data.status === 'ok' ? 'ok' : 'note';
  const localFailed = needLocal && !!error && !sponsors;

  const del = useMutation({
    mutationFn: (id: number) => deleteSponsor(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['sponsors'] });
      setDeleteTarget(null);
    },
  });

  const rows = useMemo(() => {
    const networkList = networkState === 'ok' ? network.data!.sponsors : [];
    const pointedAt = new Set(networkList.map((n) => n.localSponsorId));
    const local: RowView[] = needLocal
      ? (sponsors ?? []).map((s) => ({
          key: `local-${s.id}`, name: s.name, aliases: s.aliases, category: s.category, segmentCategory: s.segment_category,
          patterns: s.pattern_count, createdAt: s.created_at, lastMatchedAt: s.last_matched_at, local: s,
          onNetwork: source === 'all' && pointedAt.has(s.id),
        }))
      : [];
    // A network sponsor whose local match is not shown (for example hidden by Show inactive) keeps its own row.
    const shownIds = new Set(local.map((r) => r.local!.id));
    const remote: RowView[] = networkList
      .filter((n) => n.localSponsorId === null || !shownIds.has(n.localSponsorId))
      .map((n, i) => ({
        key: `network-${i}-${n.name}`, name: n.name, aliases: n.aliases, category: null, segmentCategory: null,
        patterns: n.patterns, createdAt: null, lastMatchedAt: null, local: null, onNetwork: false,
      }));
    return [...local, ...remote];
  }, [sponsors, network.data, networkState, needLocal, source]);

  const sorted = useMemo(() => {
    const matching = search ? rows.filter((r) => rowMatches(r, search)) : rows.slice();
    return matching.sort((a, b) => {
      const av = sortValue(a, sortField);
      const bv = sortValue(b, sortField);
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      const cmp = typeof av === 'number' && typeof bv === 'number' ? av - bv : String(av).localeCompare(String(bv));
      return sortDirection === 'asc' ? cmp : -cmp;
    });
  }, [rows, search, sortField, sortDirection]);

  const totalPages = Math.ceil(sorted.length / limit);
  const page = readPage('page', totalPages);
  const setPage = (next: number) => write({ page: String(next) });
  const paginated = sorted.slice((page - 1) * limit, page * limit);

  if (isLoading && needLocal) {
    return (
      <div>
        <div
          className="bg-card rounded-lg border border-border p-4 mb-6"
          role="status" aria-busy="true" aria-label="Loading"
          data-testid="skeleton-filter-card"
        >
          <div className="flex flex-wrap gap-4 items-center">
            <Skeleton className="h-8 w-40" />
            <Skeleton className="h-8 flex-1 min-w-[200px]" />
            <Skeleton className="h-8 w-28" />
            <Skeleton className="h-8 w-32" />
          </div>
        </div>
        <SkeletonRows count={6} />
      </div>
    );
  }
  if (source === 'local' && localFailed) return <QueryError title="Could not load sponsors." onRetry={() => void refetch()} retrying={isFetching} />;

  const noteStatus = network.data?.status;
  const networkNote = noteStatus && noteStatus !== 'ok' ? noteStatus : null;
  const listHidden = source === 'adsieve' && networkState !== 'ok';
  const total = sorted.length;
  const emptyMessage = rows.length > 0 ? 'No sponsors match these filters.' : 'No sponsors yet.';
  const adsieveOnly = sorted.filter((r) => r.local === null).length;
  let countText = plural(total, 'sponsor');
  if (source === 'adsieve') countText = plural(total, 'AdSieve sponsor');
  else if (source === 'all' && networkState === 'ok') countText = `${plural(total, 'sponsor')} (${total - adsieveOnly} local, ${adsieveOnly} only on AdSieve)`;

  const nameBadges = (row: RowView, showActive: boolean) => (
    <>
      {row.local === null && <Badge tone="teal" title={ADSIEVE_ONLY_TITLE} className="shrink-0">AdSieve</Badge>}
      {row.onNetwork && <Badge tone="teal" title={ALSO_ON_ADSIEVE_TITLE} className="shrink-0">Also on AdSieve</Badge>}
      {row.local && showActive && <ActiveBadge active={row.local.is_active} />}
    </>
  );

  const card = (row: RowView) => (
    // Subgrid: lines align across a row. Every card renders 5 direct children; keep row-span-5 equal.
    <div key={row.key} data-testid={row.local ? 'sponsor-card' : 'network-sponsor-card'}
      className={`${rowCard} mb-3 row-span-5 grid min-w-0 grid-cols-[minmax(0,1fr)] grid-rows-subgrid`}>
      <div className="flex items-start justify-between gap-2">
        <div className="text-sm font-medium text-foreground min-w-0 flex-1 break-words">{row.name}</div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">{nameBadges(row, true)}</div>
      </div>
      <div className="mt-2 text-xs text-muted-foreground break-words">{row.aliases.join(', ') || '-'}</div>
      <div className="mt-1 flex min-h-5 items-center gap-2 min-w-0">
        <span className="text-xs text-muted-foreground min-w-0 flex-1 break-words">{row.category || '-'}</span>
        {row.segmentCategory && <SegmentCategoryBadge category={row.segmentCategory} />}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {row.local ? (
          <>
            <span>{row.patterns} patterns</span>
            <span>created {formatDate(row.createdAt)}</span>
            <span>matched {formatDate(row.lastMatchedAt)}</span>
          </>
        ) : <span>{row.patterns} patterns on AdSieve</span>}
      </div>
      <div className="mt-3 flex items-end gap-2">
        {row.local ? (
          <>
            <button onClick={() => setEditing(row.local)} className={`${btnBase} ${btnOutline}`}>Edit</button>
            <DemoDisabled>
              <button onClick={() => setDeleteTarget(row.local)} className={`${btnBase} ${btnDestructiveOutline}`}>Delete</button>
            </DemoDisabled>
          </>
        ) : <span className="text-xs text-muted-foreground">Read only</span>}
      </div>
    </div>
  );

  const tableRowFor = (row: RowView) => (
    <tr key={row.key} data-testid={row.local ? undefined : 'network-sponsor-row'} className={tableRow}>
      <td className={`${td} overflow-hidden`}>
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm font-medium text-foreground min-w-0 flex-1 break-words">{row.name}</span>
          {nameBadges(row, row.local?.is_active === false)}
        </div>
      </td>
      <td className={`${td} overflow-hidden`}>
        <div className="text-xs text-muted-foreground break-words">{row.aliases.join(', ') || '-'}</div>
      </td>
      <td className={`${td} overflow-hidden`}>
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm text-muted-foreground min-w-0 flex-1 break-words">{row.category || '-'}</span>
          {row.segmentCategory && <SegmentCategoryBadge category={row.segmentCategory} />}
        </div>
      </td>
      <td className="px-2 py-3 whitespace-nowrap text-right text-sm tabular-nums text-foreground" title={row.local ? undefined : 'Patterns on the AdSieve network'}>{row.patterns}</td>
      <td className={`${tdMuted} whitespace-nowrap`}>{formatDate(row.createdAt)}</td>
      <td className={`${tdMuted} whitespace-nowrap`}>{formatDate(row.lastMatchedAt)}</td>
      <td className="px-2 py-3 whitespace-nowrap text-xs">
        {row.local ? (
          <div className="flex gap-1">
            <button onClick={() => setEditing(row.local)} className={`${tableActionBtn} ${btnOutline} ${focusRing}`}>Edit</button>
            <DemoDisabled>
              <button onClick={() => setDeleteTarget(row.local)} className={`${tableActionBtn} ${btnDestructiveOutline} ${focusRing}`}>Delete</button>
            </DemoDisabled>
          </div>
        ) : <span className="text-muted-foreground">Read only</span>}
      </td>
    </tr>
  );

  return (
    <div>
      {needLocal && error && sponsors && <div className="mb-6"><QueryError title="Sponsors could not be refreshed. Showing the last loaded list." onRetry={() => void refetch()} retrying={isFetching} /></div>}
      {localFailed && <div className="mb-6"><QueryError title="Could not load your sponsors." onRetry={() => void refetch()} retrying={isFetching} /></div>}
      {needNetwork && !!network.error && (
        <div className="mb-6">
          <QueryError
            title={network.data ? 'The AdSieve sponsor list could not be refreshed. Showing the last loaded list.' : 'Could not load the AdSieve sponsor list.'}
            onRetry={() => void network.refetch()} retrying={network.isFetching} retryLabel="Retry AdSieve sponsor list"
          />
        </div>
      )}
      {/* Filters + add */}
      <div className="bg-card rounded-lg border border-border p-4 mb-6">
        <div className="grid grid-cols-1 min-[375px]:grid-cols-2 lg:grid-cols-[minmax(0,1fr)_12rem_auto_auto] gap-4 items-end">
          <div className="min-w-0 min-[375px]:col-span-2 lg:col-span-1">
            <label htmlFor="sponsors-search" className={filterLabel}>Search</label>
            <input
              id="sponsors-search"
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search by name, alias, category..."
              className={`${filterControl} ${inputBase}`}
            />
          </div>
          <div className="min-w-0">
            <label htmlFor="sponsors-source" className={filterLabel}>Source</label>
            <select
              id="sponsors-source"
              value={source}
              onChange={(e) => write({ source: e.target.value })}
              className={`${filterControl} ${selectBase}`}
            >
              {SOURCE_FILTERS.map((f) => <option key={f} value={f}>{SOURCE_LABELS[f]}</option>)}
            </select>
          </div>
          {needLocal && (
            <Checkbox
              className="min-h-11 self-end pb-1"
              checked={showInactive}
              onChange={(v) => write({ inactive: v ? '1' : '' })}
              label="Show inactive"
              labelClassName="text-sm text-muted-foreground"
            />
          )}
          <button
            type="button"
            onClick={() => setEditing(null)}
            className={`${btnBase} ${btnPrimary} min-[375px]:col-span-2 lg:col-span-1 lg:col-start-4 lg:justify-self-end`}
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            Add sponsor
          </button>
        </div>
      </div>

      {networkState === 'loading' && <div className="mb-4"><SkeletonRows count={6} /></div>}
      {networkNote && <div className="mb-3"><NetworkStatusNote status={networkNote} what="AdSieve sponsor list" /></div>}

      {!listHidden && networkState !== 'loading' && (
        <>
          <div className="text-sm text-muted-foreground mb-3">{countText}</div>

          <SortControls className="xl:hidden" field={sortField} direction={sortDirection} onSort={handleSort} options={[
            { value: 'name', label: 'Name' }, { value: 'category', label: 'Category' }, { value: 'pattern_count', label: 'Patterns' },
            { value: 'created_at', label: 'Created' }, { value: 'last_matched_at', label: 'Last matched' },
          ]} />
          {/* Card layout: the 7-column table needs about 1100 CSS px with touch-sized controls */}
          {/* Row gap lives on the cards: a subgrid row gap would also pad their empty rows */}
          <div className={`xl:hidden ${cardGrid} gap-y-0 mb-1`}>
            {paginated.map(card)}
            {paginated.length === 0 && (
              <div className={`${rowCard} mb-3 min-[600px]:col-span-2 p-8 text-center text-muted-foreground`}>{emptyMessage}</div>
            )}
          </div>

          {/* Desktop table */}
          <div className={`hidden xl:block ${tableCard}`}>
            <div className="overflow-x-auto">
              <table className="w-full table-fixed">
                <colgroup>
                  <col className="w-[20%]" />
                  <col className="w-[17%]" />
                  <col className="w-[20%]" />
                  <col className="w-[9%]" />
                  <col className="w-[10%]" />
                  <col className="w-[10%]" />
                  <col className="w-[14%]" />
                </colgroup>
                <thead className={tableHead}>
                  <tr>
                    <SortHeader field="name" label="Name" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                    <th className={th}>Aliases</th>
                    <SortHeader field="category" label="Category" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                    <SortHeader field="pattern_count" label="Patterns" align="right" className="px-2" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                    <SortHeader field="created_at" label="Created" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                    <SortHeader field="last_matched_at" label="Last matched" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                    <th className={`${thBase} px-2 text-left`}>Actions</th>
                  </tr>
                </thead>
                <tbody className={tableBody}>
                  {paginated.map(tableRowFor)}
                  {paginated.length === 0 && (
                    <tr><td colSpan={7} className={tdEmpty}>{emptyMessage}</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>

          <Pagination page={page} totalPages={totalPages} total={total} onPage={setPage} />
        </>
      )}

      {editing !== undefined && (
        <SponsorEditModal
          sponsor={editing}
          onClose={() => setEditing(undefined)}
          onSaved={() => setEditing(undefined)}
        />
      )}

      {deleteTarget && (
        <ConfirmModal
          title={`Delete ${deleteTarget.name}?`}
          confirmLabel="Delete sponsor"
          pending={del.isPending}
          onCancel={() => { del.reset(); setDeleteTarget(null); }}
          onConfirm={() => del.mutate(deleteTarget.id)}
        >
          <p>This permanently removes the sponsor.</p>
          {deleteTarget.pattern_count > 0 && (
            <p className="text-warning">
              {deleteTarget.pattern_count} linked ad pattern
              {deleteTarget.pattern_count === 1 ? '' : 's'} will be unlinked (kept, not deleted).
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            Note: if this name is detected again, or it is part of the seeded list, it can reappear.
          </p>
          {del.isError && (
            <p role="alert" className="text-sm text-destructive">
              {del.error instanceof Error ? del.error.message : 'Could not delete sponsor.'}
            </p>
          )}
        </ConfirmModal>
      )}
    </div>
  );
}
