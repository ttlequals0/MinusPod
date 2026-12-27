import { useId, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { feedsQueryOptions } from '../api/feeds';
import { exportOpml } from '../api/settings';
import { getErrorMessage } from '../api/client';
import { Modal, dialogFooterBtn } from './Modal';
import Checkbox from './Checkbox';
import { btnBase, btnOutline, btnPrimary, btnSecondary, touchTarget } from './buttonStyles';
import { feedDisplayTitle } from '../utils/feedTitle';
import { Skeleton } from './Skeleton';
import { DemoDisabled } from './DemoDisabled';
import { useCulvertActive } from '../hooks/useCulvertSettings';
import AddressSelect from './AddressSelect';

interface Props {
  open: boolean;
  onClose: () => void;
}

function FeedOpmlExportDialogImpl({ onClose }: Omit<Props, 'open'>) {
  const titleId = useId();
  const { data, error: feedsError, isError: feedsFailed, isFetching, isLoading, refetch } = useQuery({
    ...feedsQueryOptions,
    select: (r) => r.feeds,
  });
  const feeds = useMemo(() => data ?? [], [data]);
  // null means every feed, including feeds returned by a later refresh.
  const [selected, setSelected] = useState<Set<string> | null>(null);
  const culvertActive = useCulvertActive();
  const [remote, setRemote] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const feedSlugs = useMemo(() => new Set(feeds.map((f) => f.slug)), [feeds]);
  const effective = useMemo(
    () => selected ? new Set([...selected].filter((slug) => feedSlugs.has(slug))) : feedSlugs,
    [selected, feedSlugs],
  );
  const allSelected = feeds.length > 0 && feeds.every((f) => effective.has(f.slug));

  function toggleAll() {
    setSelected(allSelected ? new Set() : new Set(feeds.map((f) => f.slug)));
  }

  function toggleOne(slug: string) {
    const next = new Set(effective);
    if (next.has(slug)) next.delete(slug);
    else next.add(slug);
    setSelected(next);
  }

  async function download() {
    if (effective.size === 0 || busy) return;
    setBusy(true);
    setError('');
    try {
      await exportOpml('modified', allSelected ? undefined : Array.from(effective), culvertActive && remote ? 'remote' : 'local');
      onClose();
    } catch (e) {
      setError(getErrorMessage(e, 'Could not export OPML.'));
    } finally {
      setBusy(false);
    }
  }

  const refreshMsg = getErrorMessage(feedsError, 'Could not refresh feeds.');

  return (
    <Modal
      onClose={onClose}
      closeDisabled={busy}
      closeOnEscape={!busy}
      closeOnBackdrop={!busy}
      ariaLabelledBy={titleId}
      panelClassName="w-full max-w-lg text-card-foreground"
      header={(
        <div className="min-w-0">
          <h2 id={titleId} className="text-lg font-semibold mb-1">Export OPML</h2>
          <p className="text-sm text-muted-foreground">
            Select feeds to export as ad-free subscription URLs.
          </p>
        </div>
      )}
      footer={(
        <div className="w-full space-y-3">
          {error && (
            <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive-on-tint">
              {error}
            </p>
          )}
          <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
            <button
              type="button"
              onClick={onClose}
              disabled={busy}
              className={`${dialogFooterBtn} ${btnOutline}`}
            >
              Cancel
            </button>
            <DemoDisabled>
              <button
                type="button"
                onClick={download}
                disabled={effective.size === 0 || busy}
                className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
              >
                {busy ? 'Exporting...' : `Download ${effective.size} feed${effective.size === 1 ? '' : 's'}`}
              </button>
            </DemoDisabled>
          </div>
        </div>
      )}
    >
      {culvertActive && (
        <div className="px-4 py-3 border-b border-border">
          <AddressSelect id="feed-opml-address" label="Addresses" value={remote ? 'remote' : 'local'} onChange={(v) => setRemote(v === 'remote')} />
          <p className="mt-1 text-xs text-muted-foreground">Remote addresses work from anywhere.</p>
        </div>
      )}

      <div className="px-4 py-2 border-b border-border flex items-center justify-between text-sm">
        <Checkbox
          checked={allSelected}
          onChange={toggleAll}
          disabled={feeds.length === 0}
          label={allSelected ? 'Deselect all' : 'Select all'}
          labelClassName=""
          className={touchTarget}
        />
        <span className="text-xs text-muted-foreground tabular-nums">
          {effective.size} of {feeds.length} selected
        </span>
      </div>

      <div className="p-4">
        {isLoading && (
          <div role="status" aria-busy="true" aria-label="Loading feeds" className="space-y-3 py-2">
            <Skeleton className="h-11 rounded-lg" />
            <Skeleton className="h-11 rounded-lg" />
            <Skeleton className="h-11 rounded-lg" />
          </div>
        )}
        {feedsFailed && feeds.length === 0 && (
          <div role="alert" className="space-y-3 rounded-lg border border-destructive/40 bg-destructive/10 p-3">
            <p className="text-sm text-destructive-on-tint">{getErrorMessage(feedsError, 'Could not load feeds.')}</p>
            <button
              type="button"
              onClick={() => void refetch()}
              disabled={isFetching}
              className={`${btnBase} ${btnSecondary}`}
            >
              {isFetching ? 'Loading...' : 'Retry'}
            </button>
          </div>
        )}
        {feedsFailed && feeds.length > 0 && (
          <div role="alert" className="mb-3 space-y-2 rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive-on-tint">
            <p>{refreshMsg.endsWith('.') ? refreshMsg : `${refreshMsg}.`} Showing the last loaded list.</p>
            <button
              type="button"
              onClick={() => void refetch()}
              disabled={isFetching}
              className={`${btnBase} ${btnSecondary}`}
            >
              {isFetching ? 'Refreshing...' : 'Retry'}
            </button>
          </div>
        )}
        {!isLoading && !feedsFailed && feeds.length === 0 && (
          <p className="text-sm text-muted-foreground text-center py-8">No feeds to export.</p>
        )}
        <ul className="space-y-1">
          {feeds.map((f) => {
            const title = feedDisplayTitle(f) || f.slug;
            return (
              <li key={f.slug}>
                <Checkbox
                  checked={effective.has(f.slug)}
                  onChange={() => toggleOne(f.slug)}
                  ariaLabel={`Include ${title}`}
                  label={title}
                  labelClassName="min-w-0 flex-1 text-sm text-foreground break-words sm:truncate"
                  className="-mx-2 flex w-[calc(100%+1rem)] min-h-11 items-center px-2 py-2 rounded hover:bg-accent/50 sm:min-h-0"
                />
              </li>
            );
          })}
        </ul>
      </div>
    </Modal>
  );
}

export function FeedOpmlExportDialog({ open, onClose }: Props) {
  if (!open) return null;
  return <FeedOpmlExportDialogImpl onClose={onClose} />;
}
