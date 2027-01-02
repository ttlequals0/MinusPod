import { useId, useState } from 'react';
import { EllipsisVertical } from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { bulkEpisodeAction, deleteFeedEpisode, reprocessEpisode } from '../api/feeds';
import { getErrorMessage, jobStateOf } from '../api/client';
import type { BulkActionResult, JobState, ProcessingMode } from '../api/types';
import { isActionBlocked } from '../utils/processingStage';
import { applyEpisodeJobState, jobStateFromError } from '../utils/jobStateCache';
import DropdownMenu from './DropdownMenu';
import { Modal, dialogFooterBtn } from './Modal';
import { btnBase, rowActionsTrigger, btnSecondary, btnDestructive } from './buttonStyles';
import { badgeBase, tint } from './badgeStyles';
import { cardTitle } from './pageStyles';
import { reprocessMenuItems, type ReprocessMenuMode } from '../utils/reprocessMenu';
import { useLlmEnabled } from '../hooks/useLlmEnabled';
import { DemoDisabled } from './DemoDisabled';
import { feedCapabilities } from '../pages/feeds/processingMode';

interface EpisodeRowActionsProps {
  feedSlug: string;
  episodeId: string;
  status: string;
  jobState?: JobState;
  // Stable across a reprocess, unlike status; absent on older cached rows.
  hasBeenProcessed?: boolean;
  // Saved transcript flag from the list row; undefined keeps Re-detect offered.
  transcriptAvailable?: boolean;
  feedType?: string;
  processingMode?: ProcessingMode;
  // Delete removes the episode itself (one-offs feed) instead of its downloaded files.
  hardDelete?: boolean;
}

const FILE_DELETE_COPY = {
  subtitle: 'Free downloaded space',
  title: 'Delete downloaded files?',
  confirm: 'Delete files',
  body: 'Deletes downloaded audio and resets the episode to Discovered. History is kept, and originals uploaded to local feeds are kept.',
};
const HARD_DELETE_COPY = {
  subtitle: 'Remove this episode from the feed',
  title: 'Delete this episode?',
  confirm: 'Delete episode',
  body: 'Its audio, transcript and markers are removed.',
};

// Compact row menu; Re-detect stays offered when the transcript flag is absent.
function EpisodeRowActions({
  feedSlug, episodeId, status, jobState, hasBeenProcessed, transcriptAvailable, feedType, processingMode, hardDelete,
}: EpisodeRowActionsProps) {
  const llmEnabled = useLlmEnabled();
  const queryClient = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteStatus, setDeleteStatus] = useState<string | null>(null);
  const deleteTitleId = useId();
  const mutation = useMutation({
    mutationFn: (mode: ReprocessMenuMode) => reprocessEpisode(feedSlug, episodeId, mode),
    onSuccess: (result) => {
      applyEpisodeJobState(queryClient, feedSlug, [episodeId], jobStateOf(result));
    },
    // A 409 carries the state that refused the click; apply it so the control
    // stops offering an action the server has already rejected.
    onError: (error) => {
      applyEpisodeJobState(queryClient, feedSlug, [episodeId], jobStateFromError(error));
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
      queryClient.invalidateQueries({ queryKey: ['episodes', feedSlug] });
    },
  });

  const finishDelete = (status: string) => {
    setConfirmDelete(false);
    setDeleteError(null);
    setDeleteStatus(status);
  };
  const deleteCallbacks = {
    onError: (error: unknown) => setDeleteError(getErrorMessage(error,
      hardDelete ? 'Could not delete the episode.' : 'Could not delete downloaded episode files.')),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
      queryClient.invalidateQueries({ queryKey: ['feed', feedSlug] });
      queryClient.invalidateQueries({ queryKey: ['episodes', feedSlug] });
      queryClient.invalidateQueries({ queryKey: ['episode', feedSlug, episodeId] });
    },
  };
  const deleteFilesMutation = useMutation({
    mutationFn: () => bulkEpisodeAction(feedSlug, [episodeId], 'delete'),
    onSuccess: (result: BulkActionResult) => {
      if (result.queued !== 1 || result.errors.length > 0) {
        setDeleteError(result.errors[0] || 'No files were deleted. The episode may be busy or no longer have downloaded audio.');
        return;
      }
      finishDelete('Downloaded files were deleted. The episode and its history remain.');
    },
    ...deleteCallbacks,
  });
  const hardDeleteMutation = useMutation({
    mutationFn: () => deleteFeedEpisode(feedSlug, episodeId),
    onSuccess: ({ pending }) => {
      if (pending) {
        setDeleteStatus('The episode will be deleted once its running job stops.');
        return;
      }
      finishDelete('Episode deleted.');
    },
    ...deleteCallbacks,
  });
  const deleteMutation = hardDelete ? hardDeleteMutation : deleteFilesMutation;
  const copy = hardDelete ? HARD_DELETE_COPY : FILE_DELETE_COPY;

  const deleteOnly = hardDelete && jobState === 'queued';
  const blocked = mutation.isPending || deleteMutation.isPending || (!deleteOnly && isActionBlocked(jobState, false));
  const processed = hasBeenProcessed ?? status === 'completed';
  const deletable = hardDelete
    || status === 'streamed'
    || (processed && ['completed', 'failed', 'permanently_failed', 'deferred'].includes(status));
  const errorMessage = mutation.isError
    ? getErrorMessage(mutation.error, 'Could not start processing.')
    : null;

  // A direct feed is never processed; only Delete stays.
  const canProcess = !deleteOnly && feedCapabilities({ processingMode }).canProcess;
  const menuItems = [

      ...(!canProcess ? [] : reprocessMenuItems(
        { feedType, llmEnabled, processingMode, neverProcessed: !processed,
          transcriptAvailable: processed ? transcriptAvailable : false },
        ['reprocess', 'full', 'llm'],
      ).map(({ mode, ...item }) => ({ ...item, onClick: () => mutation.mutate(mode) }))),
      ...(deletable ? [{
        title: 'Delete',
        subtitle: copy.subtitle,
        onClick: () => {
          mutation.reset();
          deleteMutation.reset();
          setDeleteError(null);
          setDeleteStatus(null);
          setConfirmDelete(true);
        },
      }] : []),
  ];

  return (
    <div className="flex items-center gap-2 max-sm:flex-col-reverse max-sm:items-end max-sm:gap-0.5">
      {errorMessage && (
        <span
          role="alert"
          title={errorMessage}
          className={`${badgeBase} whitespace-nowrap ${tint.destructive} cursor-help`}
        >
          Failed
        </span>
      )}
      {menuItems.length > 0 && <DemoDisabled>
        <DropdownMenu
          // Below sm a three-dot icon replaces the label; from sm the 6rem floor aligns rows.
          triggerLabel={(
            <>
              <EllipsisVertical className="h-5 w-5 sm:hidden" aria-hidden="true" />
              <span className="flex-1 text-center max-sm:sr-only">Actions</span>
            </>
          )}
          triggerClassName={`${btnBase} ${rowActionsTrigger} gap-1 max-sm:min-w-11 max-sm:px-0 sm:min-w-24`}
          chevronClassName="w-3 h-3 max-sm:hidden"
          disabled={blocked}
          title="Actions"
          items={menuItems}
        />
      </DemoDisabled>}
      {deleteStatus && !confirmDelete && <span role="status" className="sr-only">{deleteStatus}</span>}
      {confirmDelete && (
        <Modal
          onClose={() => setConfirmDelete(false)}
          closeDisabled={deleteMutation.isPending}
          closeOnEscape={!deleteMutation.isPending}
          ariaLabelledBy={deleteTitleId}
          panelClassName="max-w-md w-full"
          header={(
            <h2 id={deleteTitleId} className={cardTitle}>{copy.title}</h2>
          )}
          footer={(
            <>
              <button
                type="button"
                onClick={() => setConfirmDelete(false)}
                disabled={deleteMutation.isPending}
                className={`${dialogFooterBtn} ${btnSecondary} max-sm:flex-1`}
              >Cancel</button>
              <button
                type="button"
                onClick={() => {
                  if (!deletable || blocked) {
                    setDeleteError('This episode can no longer be deleted from this view.');
                    return;
                  }
                  setDeleteStatus(null);
                  setDeleteError(null);
                  deleteMutation.mutate();
                }}
                disabled={deleteMutation.isPending || blocked}
                className={`${dialogFooterBtn} ${btnDestructive} max-sm:flex-1`}
              >{deleteMutation.isPending ? 'Deleting...' : copy.confirm}</button>
            </>
          )}
        >
          <div className="p-4">
            <p className="text-sm text-muted-foreground">
              {copy.body}
            </p>
            {deleteStatus && <p role="status" className="mt-3 text-sm">{deleteStatus}</p>}
            {deleteError && <p role="alert" className="mt-3 text-sm text-destructive">{deleteError}</p>}
          </div>
        </Modal>
      )}
    </div>
  );
}

export default EpisodeRowActions;
