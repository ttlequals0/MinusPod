import { useState } from 'react';
import { useUrlParams, useUrlSearch, useUrlSort } from '../hooks/useUrlParams';
import QueryError from '../components/QueryError';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getSponsors, deleteSponsor } from '../api/sponsors';
import { Sponsor } from '../api/types';
import SponsorEditModal from '../components/SponsorEditModal';
import { ConfirmModal } from '../components/Modal';
import { SegmentCategoryBadge } from '../components/SegmentCategoryBadge';
import { Skeleton, SkeletonRows } from '../components/Skeleton';
import { Pagination } from '../components/Pagination';
import { tableBody, tableCard, tableHead, tableRow, td, tdEmpty, tdMuted, th, thBase, rowCard, cardGrid } from '../components/tableStyles';
import { SortHeader } from '../components/SortHeader';
import SortControls from '../components/SortControls';
import { formatDate } from '../utils/format';
import { sponsorNameMatch } from '../utils/sponsorSearch';
import Checkbox from '../components/Checkbox';
import { Plus } from 'lucide-react';
import { ActiveBadge } from '../components/ActiveBadge';
import { btnBase, btnPrimary, btnOutline, btnDestructiveOutline } from '../components/buttonStyles';
import { DemoDisabled } from '../components/DemoDisabled';
import { focusRing, inputBase, filterLabel, filterControl } from '../components/fieldStyles';
import { tableActionBtn } from '../components/rowActionStyles';

type SortField = 'name' | 'category' | 'pattern_count' | 'created_at' | 'last_matched_at';
const SORT_FIELDS: SortField[] = ['name', 'category', 'pattern_count', 'created_at', 'last_matched_at'];

// Page, filters, search and sort live in the URL so Back and reload return to the same place.
const SPONSOR_PARAM_DEFAULTS = { page: '1', inactive: '' };

export function SponsorsSection() {
  const queryClient = useQueryClient();
  const { read, readPage, write } = useUrlParams(SPONSOR_PARAM_DEFAULTS, { resetKey: 'page' });
  const showInactive = read('inactive') === '1';
  const [searchInput, setSearchInput, search] = useUrlSearch();
  const { sortBy: sortField, sortDirection, onSort: handleSort } = useUrlSort(SORT_FIELDS, 'name', 'asc');
  const [editing, setEditing] = useState<Sponsor | null | undefined>(undefined); // undefined = closed, null = new
  const [deleteTarget, setDeleteTarget] = useState<Sponsor | null>(null);
  const limit = 20;

  const { data: sponsors, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['sponsors', showInactive],
    queryFn: () => getSponsors(showInactive),
  });

  const del = useMutation({
    mutationFn: (id: number) => deleteSponsor(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['sponsors'] });
      setDeleteTarget(null);
    },
  });

  const filtered = sponsors?.filter((s) => {
    if (search) {
      const q = search.toLowerCase();
      return sponsorNameMatch(s.name, q) !== null
        || s.aliases.some((a) => sponsorNameMatch(a, q) !== null)
        || (s.category ?? '').toLowerCase().includes(q);
    }
    return true;
  });

  const sorted = filtered?.slice().sort((a, b) => {
    const av = a[sortField];
    const bv = b[sortField];
    if (av === null || av === undefined) return 1;
    if (bv === null || bv === undefined) return -1;
    let cmp: number;
    if (typeof av === 'number' && typeof bv === 'number') cmp = av - bv;
    else cmp = String(av).localeCompare(String(bv));
    return sortDirection === 'asc' ? cmp : -cmp;
  });

  const totalPages = Math.ceil((sorted?.length || 0) / limit);
  const page = readPage('page', totalPages);
  const setPage = (next: number) => write({ page: String(next) });
  const paginated = sorted?.slice((page - 1) * limit, page * limit);

  if (isLoading) {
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
  if (error && !sponsors) return <QueryError title="Could not load sponsors." onRetry={() => void refetch()} retrying={isFetching} />;

  return (
    <div>
      {error && <div className="mb-6"><QueryError title="Sponsors could not be refreshed. Showing the last loaded list." onRetry={() => void refetch()} retrying={isFetching} /></div>}
      {/* Filters + add */}
      <div className="bg-card rounded-lg border border-border p-4 mb-6">
        <div className="grid grid-cols-1 min-[375px]:grid-cols-2 lg:grid-cols-3 gap-4 items-end">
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
          <Checkbox
            className="min-h-11 self-end pb-1"
            checked={showInactive}
            onChange={(v) => write({ inactive: v ? '1' : '' })}
            label="Show inactive"
            labelClassName="text-sm text-muted-foreground"
          />
          <button
            type="button"
            onClick={() => setEditing(null)}
            className={`${btnBase} ${btnPrimary} min-[375px]:col-span-2 lg:col-span-1 lg:justify-self-end`}
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            Add sponsor
          </button>
        </div>
      </div>

      <div className="text-sm text-muted-foreground mb-3">{sorted?.length || 0} sponsors</div>

      <SortControls className="xl:hidden" field={sortField} direction={sortDirection} onSort={handleSort} options={[
        { value: 'name', label: 'Name' }, { value: 'category', label: 'Category' }, { value: 'pattern_count', label: 'Patterns' },
        { value: 'created_at', label: 'Created' }, { value: 'last_matched_at', label: 'Last matched' },
      ]} />
      {/* Card layout: the 7-column table needs about 1100 CSS px with touch-sized controls */}
      {/* Row gap lives on the cards: a subgrid row gap would also pad their empty rows */}
      <div className={`xl:hidden ${cardGrid} gap-y-0 mb-1`}>
        {paginated?.map((s) => (
          // Subgrid: lines align across a row. Every card renders 5 direct children; keep row-span-5 equal.
          <div key={s.id} data-testid="sponsor-card" className={`${rowCard} mb-3 row-span-5 grid min-w-0 grid-cols-[minmax(0,1fr)] grid-rows-subgrid`}>
            <div className="flex items-start justify-between gap-2">
              <div className="text-sm font-medium text-foreground min-w-0 flex-1 break-words">{s.name}</div>
              <ActiveBadge active={s.is_active} />
            </div>
            <div className="mt-2 text-xs text-muted-foreground break-words">{s.aliases.join(', ') || '-'}</div>
            <div className="mt-1 flex min-h-5 items-center gap-2 min-w-0">
              <span className="text-xs text-muted-foreground min-w-0 flex-1 break-words">{s.category || '-'}</span>
              {s.segment_category && <SegmentCategoryBadge category={s.segment_category} />}
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <span>{s.pattern_count} patterns</span>
              <span>created {formatDate(s.created_at)}</span>
              <span>matched {formatDate(s.last_matched_at)}</span>
            </div>
            <div className="mt-3 flex items-end gap-2">
              <button onClick={() => setEditing(s)} className={`${btnBase} ${btnOutline}`}>Edit</button>
              <DemoDisabled>
                <button onClick={() => setDeleteTarget(s)} className={`${btnBase} ${btnDestructiveOutline}`}>Delete</button>
              </DemoDisabled>
            </div>
          </div>
        ))}
        {paginated?.length === 0 && (
          <div className={`${rowCard} mb-3 min-[600px]:col-span-2 p-8 text-center text-muted-foreground`}>No sponsors yet.</div>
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
                <SortHeader field="pattern_count" label="Patterns" className="px-2" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="created_at" label="Created" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <SortHeader field="last_matched_at" label="Last matched" sortField={sortField} sortDirection={sortDirection} onSort={handleSort} />
                <th className={`${thBase} px-2 text-left`}>Actions</th>
              </tr>
            </thead>
            <tbody className={tableBody}>
              {paginated?.map((s) => (
                <tr key={s.id} className={tableRow}>
                  <td className={`${td} overflow-hidden`}>
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-sm font-medium text-foreground min-w-0 flex-1 break-words">{s.name}</span>
                      {!s.is_active && <ActiveBadge active={false} />}
                    </div>
                  </td>
                  <td className={`${td} overflow-hidden`}>
                    <div className="text-xs text-muted-foreground break-words">{s.aliases.join(', ') || '-'}</div>
                  </td>
                  <td className={`${td} overflow-hidden`}>
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-sm text-muted-foreground min-w-0 flex-1 break-words">{s.category || '-'}</span>
                      {s.segment_category && <SegmentCategoryBadge category={s.segment_category} />}
                    </div>
                  </td>
                  <td className="px-2 py-3 whitespace-nowrap text-sm text-foreground">{s.pattern_count}</td>
                  <td className={`${tdMuted} whitespace-nowrap`}>{formatDate(s.created_at)}</td>
                  <td className={`${tdMuted} whitespace-nowrap`}>{formatDate(s.last_matched_at)}</td>
                  <td className="px-2 py-3 whitespace-nowrap text-xs">
                    <div className="flex gap-1">
                      <button onClick={() => setEditing(s)} className={`${tableActionBtn} ${btnOutline} ${focusRing}`}>Edit</button>
                      <DemoDisabled>
                        <button onClick={() => setDeleteTarget(s)} className={`${tableActionBtn} ${btnDestructiveOutline} ${focusRing}`}>Delete</button>
                      </DemoDisabled>
                    </div>
                  </td>
                </tr>
              ))}
              {paginated?.length === 0 && (
                <tr><td colSpan={7} className={tdEmpty}>No sponsors yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <Pagination page={page} totalPages={totalPages} total={sorted?.length || 0} onPage={setPage} />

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
          pending={del.isPending}
          onCancel={() => setDeleteTarget(null)}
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
        </ConfirmModal>
      )}
    </div>
  );
}
