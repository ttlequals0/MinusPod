import { Link } from 'react-router';
import { useUrlParams } from '../hooks/useUrlParams';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  cancelAllProcessing,
  cancelProcessing,
  getProcessingEpisodes,
  getProcessingAdmission,
  getSettings,
  setQueuePriority,
  updateSettings,
} from '../api/settings';
import type { ProcessingEpisode } from '../api/settings';
import type { UpdateSettingsPayload } from '../api/types';
import { getProcessingStatus } from '../api/status';
import type { ProcessingStatus } from '../api/status';
import ProcessingQueueSection, { QUEUE_PAGE_SIZE } from './settings/ProcessingQueueSection';
import StreamingTab from './settings/StreamingSection';
import QueueControlSection from './settings/QueueControlSection';
import ReviewTab from './queue/ReviewTab';
import PageTabs from '../components/PageTabs';
import { formatDateTime } from '../utils/format';
import { getStageLabel } from '../utils/processingStage';
import LoadingSpinner from '../components/LoadingSpinner';
import ProcessingJobProgress from '../components/ProcessingJobProgress';
import QueryError from '../components/QueryError';
import { btnBase, btnDestructiveOutline } from '../components/buttonStyles';
import { focusRing } from '../components/fieldStyles';
import { tableLink } from '../components/tableStyles';
import { countPill, tint } from '../components/badgeStyles';
import { pageHeader, pageTitle, cardTitle, pageDescription } from '../components/pageStyles';
import { DemoDisabled } from '../components/DemoDisabled';

function ActiveQueue({
  status,
  activeEpisodes,
  onCancel,
  cancelIsPending,
  cancelingKey,
  loading,
  failed,
  onRetry,
}: {
  status: ProcessingStatus | undefined;
  activeEpisodes: ProcessingEpisode[];
  onCancel: (params: { slug: string; episodeId: string }) => void;
  cancelIsPending: boolean;
  cancelingKey: string | null;
  loading: boolean;
  failed: boolean;
  onRetry: () => void;
}) {
  const jobs = status?.jobs ?? (status?.currentJob ? [status.currentJob] : []);
  const hold = status?.hold;
  const schedule = status?.processingSchedule;
  const outsideSchedule = schedule?.open === false && (status?.queueLength ?? 0) > 0;
  return (
    <section className="bg-card rounded-lg border border-border p-4 sm:p-6" aria-labelledby="active-processing-title">
      <div className="flex items-start justify-between gap-3 mb-4">
        <div>
          <h2 id="active-processing-title" className={cardTitle}>In progress</h2>
          <p className="text-sm text-muted-foreground mt-0.5">Episodes currently moving through the pipeline.</p>
        </div>
        {status && status.queueLength > 0 && (
          <span className={`${countPill} ${tint.primary} shrink-0`}>
            {status.queueLength} queued
          </span>
        )}
      </div>
      {failed ? <QueryError title="Active processing is unavailable." onRetry={onRetry} /> : loading ? <LoadingSpinner size="sm" /> : jobs.length > 0 ? (
        <div className="space-y-3">
          {jobs.map((job) => (
            <ProcessingJobProgress
              key={`${job.slug}:${job.episodeId}`}
              job={job}
              elapsed={job.elapsed}
              linkTo={`/feeds/${job.slug}/episodes/${encodeURIComponent(job.episodeId)}`}
              className="rounded-lg border border-border bg-secondary/50 p-4"
              actions={(
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={() => onCancel({ slug: job.slug, episodeId: job.episodeId })}
                    disabled={cancelIsPending}
                    className={`${btnBase} ${btnDestructiveOutline}`}
                  >
                    {cancelIsPending && cancelingKey === `${job.slug}:${job.episodeId}` ? 'Canceling...' : 'Cancel'}
                  </button>
                </DemoDisabled>
              )}
            />
          ))}
        </div>
      ) : activeEpisodes.length > 0 ? (
        <div className="space-y-2">
          {activeEpisodes.map((episode) => (
            <div key={`${episode.slug}:${episode.episodeId}`} className="rounded-lg border border-border bg-secondary/50 p-4 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <Link
                  to={`/feeds/${episode.slug}/episodes/${encodeURIComponent(episode.episodeId)}`}
                  className={`block font-medium truncate ${tableLink}`}
                >
                  {episode.title}
                </Link>
                <p className="text-sm text-muted-foreground truncate">{episode.podcast}{episode.stage ? `, ${getStageLabel(episode.stage)}` : ''}</p>
              </div>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => onCancel({ slug: episode.slug, episodeId: episode.episodeId })}
                  disabled={cancelIsPending}
                  className={`${btnBase} ${btnDestructiveOutline}`}
                >
                  {cancelIsPending && cancelingKey === `${episode.slug}:${episode.episodeId}` ? 'Canceling...' : 'Cancel'}
                </button>
              </DemoDisabled>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">No episodes are processing right now.</p>
      )}
      {(outsideSchedule || (hold && (hold.queuePaused || hold.offlineHeld > 0 || hold.offlineServices.some((s) => s.held > 0 || s.reachable === false)))) && (
        <div className="mt-4 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-foreground">
          <p className="font-medium text-warning-on-tint">Queue hold</p>
          {outsideSchedule && (
            <p className="mt-1">
              Processing is outside its schedule. Running episodes finish and the rest wait
              {schedule.nextChangeAt ? ` until ${formatDateTime(schedule.nextChangeAt)}` : ' for the next window'}.
            </p>
          )}
          {hold?.queuePaused && <p className="mt-1">New work is waiting for the provider limit to reset.</p>}
          {hold?.offlineServices.map((service) => (
            <p key={service.service} className="mt-1">
              {service.service}: {service.reachable === false ? 'unreachable' : service.reachable === true ? 'reachable' : 'not checked yet'}, {service.held} waiting
            </p>
          ))}
        </div>
      )}
    </section>
  );
}

const QUEUE_TABS = [
  { value: 'queue', label: 'Queue' },
  { value: 'review', label: 'Episode review' },
  { value: 'streaming', label: 'Streaming' },
] as const;

// Tab and queue page live in the URL so Back and reload return to the same place.
const QUEUE_TAB_VALUES = QUEUE_TABS.map((t) => t.value);
const QUEUE_PARAM_DEFAULTS = { tab: 'queue', page: '1' };

function QueuePage() {
  const queryClient = useQueryClient();
  const { readOneOf, readPage, write } = useUrlParams(QUEUE_PARAM_DEFAULTS, { resetKey: 'page' });
  const activeTab = readOneOf('tab', QUEUE_TAB_VALUES, 'queue');
  const queuePage = readPage('page');
  const setQueuePage = (next: number) => write({ page: String(next) });
  const episodes = useQuery({
    queryKey: ['processing-episodes', queuePage],
    queryFn: () => getProcessingEpisodes({
      queueOffset: (queuePage - 1) * QUEUE_PAGE_SIZE,
      queueLimit: QUEUE_PAGE_SIZE,
    }),
    placeholderData: keepPreviousData,
    refetchInterval: 5000,
  });
  const status = useQuery({
    queryKey: ['processing-status'],
    queryFn: getProcessingStatus,
    enabled: false,
  });
  const settings = useQuery({ queryKey: ['settings'], queryFn: getSettings });
  const admission = useQuery({ queryKey: ['processing-admission'], queryFn: getProcessingAdmission });
  const cancel = useMutation({
    mutationFn: (params: { slug: string; episodeId: string }) => cancelProcessing(params.slug, params.episodeId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['processing-episodes'] });
      queryClient.invalidateQueries({ queryKey: ['processing-status'] });
      queryClient.invalidateQueries({ queryKey: ['status'] });
    },
  });
  const cancelAll = useMutation({
    mutationFn: cancelAllProcessing,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['processing-episodes'] });
      queryClient.invalidateQueries({ queryKey: ['processing-admission'] });
      queryClient.invalidateQueries({ queryKey: ['processing-status'] });
      queryClient.invalidateQueries({ queryKey: ['status'] });
    },
  });
  const priority = useMutation({
    mutationFn: ({ slug, episodeId, ...change }: { slug: string; episodeId: string; priority?: number; delta?: number }) =>
      setQueuePriority(slug, episodeId, change),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['processing-episodes'] }),
  });
  const tunable = useMutation({
    mutationFn: (payload: UpdateSettingsPayload) => updateSettings(payload),
    onSuccess: (_data, payload) => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      if ('queueOrder' in payload) queryClient.invalidateQueries({ queryKey: ['processing-episodes'] });
    },
  });
  const configured = settings.data;

  return (
    <div className="max-w-7xl mx-auto space-y-4 pb-20">
      <div className={pageHeader}>
        <div>
          <h1 className={pageTitle}>Queue</h1>
          <p className={pageDescription}>Monitor active processing and manage queued episodes.</p>
        </div>
      </div>

      <PageTabs id="queue" label="Queue sections" tabs={QUEUE_TABS} active={activeTab}
        onChange={(value) => write({ tab: value })} />

      {activeTab === 'review' ? <ReviewTab /> : activeTab === 'streaming' ? (
      <div role="tabpanel" id="queue-panel-streaming" aria-labelledby="queue-tab-streaming">
        <StreamingTab />
      </div>
      ) : (
      <div role="tabpanel" id="queue-panel-queue" aria-labelledby="queue-tab-queue" className="space-y-4">
        <ActiveQueue
          status={status.data}
          activeEpisodes={(episodes.data ?? []).filter((episode) => episode.stage !== 'queued')}
          onCancel={(params) => cancel.mutate(params)}
          cancelIsPending={cancel.isPending}
          cancelingKey={cancel.variables ? `${cancel.variables.slug}:${cancel.variables.episodeId}` : null}
          loading={status.isPending && episodes.isPending}
          failed={episodes.isError && !episodes.data && !status.data}
          onRetry={() => { void episodes.refetch(); void status.refetch(); }}
        />
        {cancel.isError && <p role="alert" className="text-sm text-destructive">Could not cancel the selected episode. Refresh and try again.</p>}
        {priority.isError && <p role="alert" className="text-sm text-destructive">Could not update queue priority. Refresh and try again.</p>}

        {settings.isPending && <LoadingSpinner size="sm" />}
        {settings.isError && <p role="alert" className="text-sm text-destructive">Could not load queue controls.</p>}
        {configured && <QueueControlSection
          storageKey="queue-page-control"
          processNewEpisodesFirst={configured?.processNewEpisodesFirst?.value ?? configured?.defaults.processNewEpisodesFirst ?? true}
          onProcessNewEpisodesFirstChange={(value) => tunable.mutate({ processNewEpisodesFirst: value })}
          queueManualBoost={configured?.queueManualBoost?.value ?? 20}
          onQueueManualBoostChange={(value) => tunable.mutate({ queueManualBoost: value })}
          queueFreshBoost={configured?.queueFreshBoost?.value ?? 5}
          onQueueFreshBoostChange={(value) => tunable.mutate({ queueFreshBoost: value })}
          queueBulkBoost={configured?.queueBulkBoost?.value ?? 0}
          onQueueBulkBoostChange={(value) => tunable.mutate({ queueBulkBoost: value })}
          queueOrder={configured?.queueOrder?.value ?? 'queued'}
          queueOrderOptions={configured?.queueOrder?.options}
          onQueueOrderChange={(value) => tunable.mutate({ queueOrder: value })}
        />}
        {tunable.isError && <p role="alert" className="text-sm text-destructive">Could not save queue controls. Try again.</p>}

        {episodes.isPending && <LoadingSpinner size="sm" />}
        {episodes.isError && <p role="alert" className="text-sm text-destructive">Could not load queued episodes.</p>}
        {episodes.data && <ProcessingQueueSection
          processingEpisodes={episodes.data}
          showActive={false}
          defaultOpen
          storageKey="queue-page-episodes"
          onCancel={(params) => cancel.mutate(params)}
          cancelIsPending={cancel.isPending}
          onCancelAll={() => cancelAll.mutateAsync()}
          cancelAllIsPending={cancelAll.isPending}
          cancelAllFailed={cancelAll.isError}
          cancelingKey={cancel.variables ? `${cancel.variables.slug}:${cancel.variables.episodeId}` : null}
          queuePage={queuePage}
          onQueuePage={setQueuePage}
          onPriorityChange={(params) => priority.mutate(params)}
          priorityIsPending={priority.isPending}
        />}
        {admission.data?.paused && (
          <p className="text-sm text-muted-foreground">
            New work is paused. <Link to="/settings" className={`text-primary hover:underline ${focusRing}`}>Open settings</Link> to change other processing defaults.
          </p>
        )}
      </div>
      )}
    </div>
  );
}

export default QueuePage;
