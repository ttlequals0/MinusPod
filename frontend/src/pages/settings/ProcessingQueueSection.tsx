import { useEffect, useState } from 'react';
import { Minus, Plus } from 'lucide-react';
import { Link } from 'react-router';
import type { ProcessingEpisode } from '../../api/settings';
import type { QueueAdmission } from '../../api/types';
import { formatDateTime } from '../../utils/format';
import CollapsibleSection from '../../components/CollapsibleSection';
import { Pagination } from '../../components/Pagination';
import NumberInput from '../../components/NumberInput';
import { getStageLabel } from '../../utils/processingStage';
import { getProcessingAdmission, setProcessingAdmission } from '../../api/settings';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { btnBase, btnSecondary, btnGhost, btnDestructive, btnDestructiveOutline } from '../../components/buttonStyles';
import { inputBase } from '../../components/fieldStyles';
import { rowCard, tableBody, tableCard, tableHead, tableLink, tableRow, td, tdMuted, tdNum, th, thRight } from '../../components/tableStyles';
import { subHeading } from '../../components/pageStyles';
import { iconTarget, iconVisual } from '../../components/rowActionStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { Badge } from '../../components/Badge';
import { ConfirmModal, captureDialogTrigger } from '../../components/Modal';

const STORAGE_KEY = 'settings-section-processing-queue';

// Rows per page of the waiting list. Page state lives in the host
// (Settings.tsx) because this panel remounts on idle<->active transitions.
export const QUEUE_PAGE_SIZE = 25;

// Priority bounds mirror QUEUE_PRIORITY_MIN/MAX on the endpoint. The step is
// 5 so a row clears the fresh-episode boost in one click and the manual boost
// in four, rather than twenty.
const PRIORITY_MIN = -1000;
const PRIORITY_MAX = 1000;
const PRIORITY_STEP = 5;

interface ProcessingQueueSectionProps {
  processingEpisodes: ProcessingEpisode[] | undefined;
  showActive?: boolean;
  defaultOpen?: boolean;
  storageKey?: string;
  onCancel: (params: { slug: string; episodeId: string }) => void;
  cancelIsPending: boolean;
  /** Cancels every active run and queued episode; the section closes its confirm dialog when it resolves. */
  onCancelAll?: () => Promise<unknown>;
  cancelAllIsPending?: boolean;
  cancelAllFailed?: boolean;
  /** `slug:episodeId` of the row a cancel is in flight for, if any. */
  cancelingKey?: string | null;
  /** 1-based page of the waiting list. */
  queuePage: number;
  onQueuePage: (page: number) => void;
  onPriorityChange: (
    params: { slug: string; episodeId: string; priority?: number; delta?: number },
  ) => void;
  priorityIsPending: boolean;
}

function episodeKey(episode: ProcessingEpisode): string {
  return `${episode.slug}:${episode.episodeId}`;
}

// Known machine reasons get a readable label; anything else prints as sent.
const ADMISSION_REASONS: Record<string, string> = {
  outside_schedule: 'outside the processing schedule',
};

// Multi-stage routing makes a generic hold hard to diagnose, so a blocked row
// names the phase, the account slot, the reason and when the block lifts.
function AdmissionNote({ admission }: { admission?: QueueAdmission | null }) {
  if (!admission?.blocked) return null;
  const scope = [
    admission.phase ? `${admission.phase} phase` : null,
    admission.slot ? `${admission.slot} account` : null,
  ].filter(Boolean).join(', ');
  return (
    <p className="mt-1 text-xs text-warning">
      Held{scope ? ` on the ${scope}` : ''}
      {admission.reason ? `: ${ADMISSION_REASONS[admission.reason] ?? admission.reason}` : ''}
      {admission.resumesAt ? `. Resumes ${formatDateTime(admission.resumesAt)}` : ''}
    </p>
  );
}

function ProcessingQueueSection({
  processingEpisodes,
  showActive = true,
  defaultOpen,
  storageKey,
  onCancel,
  cancelIsPending,
  onCancelAll,
  cancelAllIsPending = false,
  cancelAllFailed = false,
  cancelingKey,
  queuePage,
  onQueuePage,
  onPriorityChange,
  priorityIsPending,
}: ProcessingQueueSectionProps) {
  const queryClient = useQueryClient();
  const admission = useQuery({
    queryKey: ['processing-admission'], queryFn: getProcessingAdmission,
  });
  const updateAdmission = useMutation({
    mutationFn: (paused: boolean) => setProcessingAdmission(paused),
    onSuccess: (data) => queryClient.setQueryData(['processing-admission'], data),
  });
  const [confirmingCancelAll, setConfirmingCancelAll] = useState(false);
  const episodes = processingEpisodes ?? [];
  const active = episodes.filter((e) => e.stage !== 'queued');
  const queued = episodes.filter((e) => e.stage === 'queued');
  const hasProcessing = showActive ? episodes.length > 0 : queued.length > 0;

  // Every entry carries the whole-backlog total, so a page whose rows all
  // deduped away still pages correctly instead of collapsing to one page.
  const queueTotal = episodes.find((episode) => episode.queueTotal != null)?.queueTotal ?? queued.length;
  const totalPages = Math.max(1, Math.ceil(queueTotal / QUEUE_PAGE_SIZE));
  const page = Math.min(queuePage, totalPages);
  // queueTotal only arrives with the response, so the host cannot clamp
  // before fetching; correct it here when a shrinking backlog strands the
  // pager on a page past the end.
  useEffect(() => {
    if (page !== queuePage) onQueuePage(page);
  }, [page, queuePage, onQueuePage]);

  // Write synchronously (before key-triggered remount) so the new
  // CollapsibleSection reads it. Tracked in state so we only write on
  // transitions, not every 5s poll cycle.
  const [prevHasProcessing, setPrevHasProcessing] = useState(false);
  if (hasProcessing !== prevHasProcessing) {
    setPrevHasProcessing(hasProcessing);
    if (hasProcessing) {
      localStorage.setItem(STORAGE_KEY, 'true');
    }
  }

  const cancelButton = (episode: ProcessingEpisode) => {
    const isCanceling = cancelIsPending && cancelingKey === episodeKey(episode);
    return (
      <DemoDisabled>
        <button
          onClick={() => onCancel({ slug: episode.slug, episodeId: episode.episodeId })}
          disabled={cancelIsPending}
          className={`${btnBase} ${btnDestructive} shrink-0`}
        >
          {isCanceling ? 'Canceling...' : 'Cancel'}
        </button>
      </DemoDisabled>
    );
  };

  const priorityControl = (episode: ProcessingEpisode) => {
    // Display-queue-only entries carry a null priority: nothing to reorder.
    if (episode.priority == null) return null;
    const row = { slug: episode.slug, episodeId: episode.episodeId };
    // Steps go as a delta so the server adds them; sending priority+5 from a
    // list that refetches every 5s would drop a click made on a stale value.
    const step = (delta: number) => onPriorityChange({ ...row, delta });
    const stepBtn = (delta: number, Icon: typeof Minus, verb: string) => (
      <button
        type="button"
        onClick={() => step(delta)}
        disabled={priorityIsPending}
        aria-label={`${verb} priority for ${episode.title}`}
        className={iconTarget}
      >
        <span className={`${iconVisual} ${btnGhost}`}>
          <Icon className="w-4 h-4" aria-hidden="true" />
        </span>
      </button>
    );
    return (
      <div className="flex items-center gap-1 shrink-0">
        {stepBtn(-PRIORITY_STEP, Minus, 'Lower')}
        <NumberInput
          value={episode.priority}
          min={PRIORITY_MIN}
          max={PRIORITY_MAX}
          step={PRIORITY_STEP}
          fallback={episode.priority}
          parse={(s) => parseInt(s, 10)}
          disabled={priorityIsPending}
          commitOn="blur"
          ariaLabel={`Priority for ${episode.title}`}
          onCommit={(priority) => {
            if (priority !== episode.priority) onPriorityChange({ ...row, priority });
          }}
          className={`${inputBase} w-16 text-center tabular-nums`}
        />
        {stepBtn(PRIORITY_STEP, Plus, 'Raise')}
      </div>
    );
  };

  return (
    <CollapsibleSection
      title="Processing queue"
      defaultOpen={defaultOpen}
      storageKey={storageKey ?? STORAGE_KEY}
      key={hasProcessing ? 'processing-active' : 'processing-idle'}
    >
      {admission.isError && (
        <p role="alert" className="mb-4 text-sm text-destructive">Could not load queue admission status.</p>
      )}
      {admission.data ? (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 border-b border-border pb-5">
          <div>
            <h3 className={subHeading}>Processing admission</h3>
            <p className="text-xs text-muted-foreground">
            {admission.data.paused
                ? `${admission.data.activeRuns ?? 0} active ${(admission.data.activeRuns ?? 0) === 1 ? 'run is' : 'runs are'} draining. New work stays queued.`
                : `${admission.data.activeRuns ?? 0} active ${(admission.data.activeRuns ?? 0) === 1 ? 'run' : 'runs'} and ${admission.data.queuedEpisodes ?? 0} queued ${(admission.data.queuedEpisodes ?? 0) === 1 ? 'episode' : 'episodes'}.`}
            </p>
            {updateAdmission.isError && (
              <p role="alert" className="mt-1 text-xs text-destructive">Could not update queue admission. Try again.</p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <DemoDisabled>
              <button
                type="button"
                onClick={() => updateAdmission.mutate(!admission.data.paused)}
                disabled={updateAdmission.isPending}
                className={`${btnBase} ${btnSecondary}`}
              >
                {admission.data.paused ? 'Resume new work' : 'Pause new work'}
              </button>
            </DemoDisabled>
            {onCancelAll && (
              <DemoDisabled>
                <button
                  type="button"
                  onClick={(event) => { captureDialogTrigger(event); setConfirmingCancelAll(true); }}
                  disabled={cancelAllIsPending || admission.data.activeRuns + admission.data.queuedEpisodes === 0}
                  className={`${btnBase} ${btnDestructiveOutline}`}
                >
                  {cancelAllIsPending ? 'Canceling...' : 'Cancel all'}
                </button>
              </DemoDisabled>
            )}
          </div>
        </div>
      ) : null}
      {confirmingCancelAll && onCancelAll && (
        <ConfirmModal
          title="Cancel all processing?"
          confirmLabel="Cancel all processing"
          busyLabel="Canceling..."
          pending={cancelAllIsPending}
          onCancel={() => setConfirmingCancelAll(false)}
          onConfirm={() => { onCancelAll().then(() => setConfirmingCancelAll(false), () => undefined); }}
        >
          <p>This stops every active run and removes every queued episode from the queue. Cancelled episodes go back to pending.</p>
          {cancelAllFailed && <p role="alert" className="text-destructive">Could not cancel the queue. Try again.</p>}
        </ConfirmModal>
      )}
      {hasProcessing ? (
        <div className="space-y-4">
          {showActive && active.length > 0 && (
            <div className="space-y-2">
              {active.map((episode) => (
                <div
                  key={episodeKey(episode)}
                  className="bg-secondary/50 rounded-lg border border-border p-4 flex justify-between items-center gap-3"
                >
                  <div className="flex-1 min-w-0">
                    <Link
                      to={`/feeds/${episode.slug}/episodes/${encodeURIComponent(episode.episodeId)}`}
                      className={`block font-medium truncate ${tableLink}`}
                    >
                      {episode.title}
                    </Link>
                    <div className="flex items-center gap-2 min-w-0">
                      <p className="text-sm text-muted-foreground truncate">
                        {episode.podcast}
                        {episode.stage ? ` · ${getStageLabel(episode.stage)}` : ''}
                      </p>
                      {episode.lane === 'stream' && <Badge tone="secondary" className="shrink-0">Stream</Badge>}
                    </div>
                  </div>
                  {cancelButton(episode)}
                </div>
              ))}
            </div>
          )}

          {queued.length > 0 && (
            <div className="space-y-2">
              <p className="text-sm font-medium text-muted-foreground">
                Waiting ({queueTotal})
              </p>
              <div className={`hidden xl:block ${tableCard}`}>
                <table className="w-full">
                  <thead className={tableHead}>
                    <tr>
                      <th scope="col" className={thRight}>Position</th>
                      <th scope="col" className={th}>Episode</th>
                      <th scope="col" className={th}>Podcast</th>
                      <th scope="col" className={thRight}>Priority</th>
                      <th scope="col" className={thRight}><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody className={tableBody}>
                    {queued.map((episode) => (
                      <tr key={episodeKey(episode)} className={tableRow}>
                        <td className={tdNum}>{episode.queuePosition}</td>
                        <td className={td}>
                          <Link
                            to={`/feeds/${episode.slug}/episodes/${encodeURIComponent(episode.episodeId)}`}
                            className={`${tableLink} block truncate max-w-[320px]`}
                            title={episode.title}
                          >
                            {episode.title}
                          </Link>
                          <AdmissionNote admission={episode.admission} />
                        </td>
                        <td className={tdMuted}>
                          <span className="block truncate max-w-[220px]" title={episode.podcast}>{episode.podcast}</span>
                          {episode.lane === 'stream' && <Badge tone="secondary">Stream</Badge>}
                        </td>
                        <td className={td}><div className="flex justify-end">{priorityControl(episode)}</div></td>
                        <td className={`${td} text-right`}>{cancelButton(episode)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="space-y-2 xl:hidden" data-testid="queue-cards">
              {queued.map((episode) => (
                <div
                  key={episodeKey(episode)}
                  className={`${rowCard} flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3`}
                >
                  <div className="flex items-center gap-3 min-w-0 sm:flex-1">
                    <span className="text-sm text-muted-foreground tabular-nums min-w-6 shrink-0 text-right">
                      {episode.queuePosition}
                    </span>
                    <div className="min-w-0">
                      <Link
                        to={`/feeds/${episode.slug}/episodes/${encodeURIComponent(episode.episodeId)}`}
                        className={`block text-sm font-medium truncate ${tableLink}`}
                      >
                        {episode.title}
                      </Link>
                      <div className="flex items-center gap-2 min-w-0">
                        <p className="text-xs text-muted-foreground truncate">{episode.podcast}</p>
                        {episode.lane === 'stream' && <Badge tone="secondary" className="shrink-0">Stream</Badge>}
                      </div>
                      <AdmissionNote admission={episode.admission} />
                    </div>
                  </div>
                  <div className="flex items-center justify-end gap-2 shrink-0">
                    {priorityControl(episode)}
                    {cancelButton(episode)}
                  </div>
                </div>
              ))}
              </div>
              <Pagination
                page={page}
                totalPages={totalPages}
                total={queueTotal}
                onPage={onQueuePage}
              />
            </div>
          )}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          {showActive ? 'No episodes processing or queued.' : 'No queued episodes.'}
        </p>
      )}
    </CollapsibleSection>
  );
}

export default ProcessingQueueSection;
