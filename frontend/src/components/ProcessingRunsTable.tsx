import { Fragment, ReactNode, useState } from 'react';
import { ChevronDown, ChevronRight, Info } from 'lucide-react';
import { EpisodeProcessingRun, LLM_PROVIDER_LABELS, LlmProvider, ProcessingRunTimings, RunPhaseUsage } from '../api/types';
import { fullReprocessTitle, reprocessModeLabel } from '../utils/reprocessMenu';
import { cacheHit, formatCost, formatDateTime, formatElapsed, formatPercent, formatTokenCount, sentenceCase } from '../utils/format';
import DisclosureButton from './DisclosureButton';
import CopyButton from './CopyButton';
import CostAmount from './CostAmount';
import StatusBadge from './StatusBadge';
import { focusRing } from './fieldStyles';
import { badgeBase, tint } from './badgeStyles';
import { tableCard, tableHead, thBase } from './tableStyles';
import { formatStorage } from '../pages/settings/settingsUtils';

interface ProcessingRunsTableProps {
  runs: EpisodeProcessingRun[];
  // Feed-declared episode duration (itunes:duration), for the DAI note.
  rssDuration?: number | null;
  // Names a full-reprocess run like the feed's menu does.
  feedType?: string;
}

// Downloaded copies routinely differ from the feed's declared duration by a
// few seconds; only a gap of minutes signals varying DAI fill.
const RSS_DELTA_NOTE_SECONDS = 120;

const TIMING_STAGES = [
  ['downloadSeconds', 'Download'],
  ['sponsorblockSeconds', 'SponsorBlock lookup'],
  ['transcriptionSeconds', 'Transcription'],
  ['transcriptDiffSeconds', 'Transcript diff'],
  ['differentialSeconds', 'Differential'],
  ['audioAnalysisSeconds', 'Audio analysis'],
  ['detectionSeconds', 'Detection'],
  ['refineValidateSeconds', 'Refine and validate'],
  ['cutSeconds', 'Cut'],
  ['verificationSeconds', 'Verification'],
  ['normalizationSeconds', 'Normalization'],
  ['assetsSeconds', 'Assets'],
  ['finalizeSeconds', 'Save episode and feed'],
] as const;

type TimingKey = keyof ProcessingRunTimings;

function rssDeltaNote(runs: EpisodeProcessingRun[], rssDuration?: number | null): string | null {
  // Most recent run that actually downloaded audio: recuts and early
  // failures carry no blob and must not hide the DAI signal.
  const downloaded = [...runs].reverse()
    .map((run) => run.stats?.downloadedDuration)
    .find((d) => d != null);
  if (!downloaded || !rssDuration) return null;
  const delta = downloaded - rssDuration;
  if (Math.abs(delta) < RSS_DELTA_NOTE_SECONDS) return null;
  const direction = delta > 0 ? 'longer' : 'shorter';
  return `The latest download is ${formatElapsed(Math.abs(delta))} ${direction} ` +
    'than the duration the feed declares. Dynamically inserted ad loads vary per download.';
}

// A run total with unpriced phase rows behind it reads as a floor, not as
// the full bill.
function RunCost({ run, compact }: { run: EpisodeProcessingRun; compact?: boolean }) {
  const unpriced = (run.phases ?? []).filter((p) => p.costUsd == null).length;
  return <CostAmount amount={run.llmCost} unpricedCount={unpriced} unit="phase group" compact={compact} />;
}

interface RowToggle {
  expanded: boolean;
  onToggle: () => void;
}

// A failed run with a message, or a chapter-degraded completed run, carries details shown in the expanded row.
function runDetailKind(run: EpisodeProcessingRun): 'error' | 'warning' | null {
  if (run.status === 'failed') return run.errorMessage ? 'error' : null;
  return run.stats?.chaptersDegraded ? 'warning' : null;
}

// One-line badge in every state so collapsed rows keep one height; a run with details makes the badge its trigger.
function RunResult({ run, row }: { run: EpisodeProcessingRun; row?: RowToggle }) {
  const kind = runDetailKind(run);
  if (!kind || !row) return <StatusBadge status={run.status === 'failed' ? 'failed' : 'completed'} />;
  const isError = kind === 'error';
  const noun = isError ? 'error' : 'warning';
  return (
    <button
      type="button"
      onClick={row.onToggle}
      aria-expanded={row.expanded}
      aria-label={`${row.expanded ? 'Hide' : 'Show'} ${noun} for run #${run.runNumber}`}
      title={isError ? 'failed' : 'completed with chapter warning'}
      className={`${badgeBase} ${isError ? tint.destructive : tint.warning} gap-1 ${focusRing}`}
    >
      {isError ? 'Failed' : 'Warning'}
      {row.expanded ? <ChevronDown className="w-4 h-4" aria-hidden="true" /> : <ChevronRight className="w-4 h-4" aria-hidden="true" />}
    </button>
  );
}

function RunResultDetails({ run }: { run: EpisodeProcessingRun }) {
  const kind = runDetailKind(run);
  if (kind === 'error' && run.errorMessage) {
    return (
      <div className="max-w-3xl whitespace-normal break-words rounded border border-destructive/40 bg-destructive/10 p-2 text-xs text-destructive-on-tint">
        <p className="font-medium">Run failed</p>
        <p className="mt-1">{run.errorMessage}</p>
        <CopyButton text={run.errorMessage} label="Copy error" copiedLabel="Error copied" />
      </div>
    );
  }
  if (kind === 'warning') {
    return (
      <div className="max-w-3xl whitespace-normal break-words rounded border border-warning/40 bg-warning/10 p-2 text-xs">
        <p className="font-medium">Completed with chapter warning</p>
        {run.stats?.chaptersDegradedReason && <p className="mt-1">{run.stats.chaptersDegradedReason}</p>}
        <p className="mt-1">Check Settings &gt; AI models, or regenerate chapters after recovery.</p>
      </div>
    );
  }
  return null;
}

function transcriptDiffGaps(run: EpisodeProcessingRun): string {
  const diff = run.stats?.transcriptDiff;
  switch (diff?.status) {
    case 'ok': return String(diff.spans);
    case 'unreliable': return 'unreliable';
    case 'empty': return 'empty transcript';
    case 'error': return 'failed';
    default: return '-';
  }
}

function transcriptDiffMatch(run: EpisodeProcessingRun): string {
  const coverage = run.stats?.transcriptDiff?.coverage;
  return coverage != null ? formatPercent(coverage) : '-';
}

function windowsAnswered(run: EpisodeProcessingRun): string {
  const w = run.stats?.windows;
  if (!w?.total) return '-';
  return `${w.total - w.failed} of ${w.total}`;
}

function adsCut(run: EpisodeProcessingRun): number | null {
  if (run.stats?.mode === 'chapters') return null;
  return run.stats?.markers?.cut ?? run.adsDetected;
}

function removedSeconds(run: EpisodeProcessingRun): string {
  const s = run.stats?.secondsRemoved;
  return s == null ? '-' : formatElapsed(s);
}

function runTime(run: EpisodeProcessingRun): string {
  return run.processingDurationSeconds != null ? formatElapsed(run.processingDurationSeconds) : '-';
}

function audioLength(run: EpisodeProcessingRun): string {
  return run.stats?.downloadedDuration ? formatElapsed(run.stats.downloadedDuration) : '-';
}

function fileSizes(run: EpisodeProcessingRun): string {
  const before = run.stats?.originalSizeBytes;
  const after = run.stats?.processedSizeBytes;
  const text = (bytes: number) => formatStorage(bytes / (1024 * 1024));
  if (before != null && after != null) return `${text(before)} to ${text(after)}`;
  if (before != null) return `${text(before)} downloaded`;
  if (after != null) return `${text(after)} processed`;
  return '-';
}

function totalTokens(run: EpisodeProcessingRun): string {
  return formatTokenCount(run.inputTokens + run.outputTokens);
}

function timingValue(run: EpisodeProcessingRun, key: TimingKey): string {
  const timings = run.stats?.timings;
  if (run.stats?.mode === 'chapters' && key !== 'chaptersSeconds' && key !== 'ffmpegSeconds') {
    return 'Not applicable';
  }
  if (key === 'transcriptionSeconds' && run.stats?.transcriptionSkipped) return 'Skipped';
  if (key === 'detectionSeconds' && run.stats?.detectionSkipped) return 'Skipped';
  if (key === 'verificationSeconds' && run.stats?.verificationSkipped) return 'Skipped';
  if ((key === 'detectionSeconds' || key === 'verificationSeconds') && run.stats?.cueOnly) {
    return 'Not applicable';
  }
  if (key === 'audioAnalysisSeconds' && run.stats?.audioAnalysisSkipped) return 'Skipped';
  if (key === 'normalizationSeconds' && run.stats?.normalizationSkipped === true) {
    return 'Skipped';
  }
  const value = timings?.[key];
  if (value != null) return formatElapsed(value);
  if (!timings) return 'Timing unavailable';
  return 'Unavailable';
}

// Bordered panel with a heading row; the expanded run area is a stack of these.
function Panel({ heading, children }: { heading: string; children: ReactNode }) {
  return (
    <section aria-label={heading} className={tableCard}>
      <h4 className="border-b border-border bg-muted/40 px-3 py-2 text-xs font-medium">{heading}</h4>
      {children}
    </section>
  );
}

// Label left, value right, hairline below; the last rule is clipped by the list wrapper.
function PanelRow({ label, value, title, className = '' }: { label: string; value: ReactNode; title?: string; className?: string }) {
  return (
    <div className={`flex justify-between gap-3 border-b border-border/40 py-1.5 ${className}`.trim()}>
      <dt className="text-muted-foreground" title={title}>{label}</dt>
      <dd className="text-right tabular-nums">{value}</dd>
    </div>
  );
}

// Two rows sharing one grid wrapper, so a dl group can hold an indented sub-row without a nested div.
function PanelCells({ label, value, indent }: { label: string; value: ReactNode; indent?: boolean }) {
  const cell = 'border-b border-border/40 py-1.5';
  return (
    <>
      <dt className={`${cell} pr-3 text-muted-foreground ${indent ? 'ml-3' : ''}`.trim()}>{label}</dt>
      <dd className={`${cell} text-right tabular-nums`}>{value}</dd>
    </>
  );
}

// Chapters runs inside Assets and FFmpeg is summed across stages, so both are listed apart.
function TimingBreakdown({ run }: { run: EpisodeProcessingRun }) {
  if (!run.stats?.timings) {
    return <p className="text-xs text-muted-foreground">Timing unavailable for this run</p>;
  }
  const chaptersOnly = run.stats.mode === 'chapters';
  const stages = TIMING_STAGES.filter(
    ([key]) => key !== 'sponsorblockSeconds' || run.stats?.timings?.sponsorblockSeconds != null,
  );
  return (
    <Panel heading="Elapsed by stage">
      <div className="overflow-hidden px-3 text-xs">
        <dl className="-mb-px grid grid-cols-1 gap-x-6 sm:grid-cols-2 lg:grid-cols-3">
          {stages.map(([key, label]) => (
            <div key={key} className="grid grid-cols-[1fr_auto]">
              {key === 'assetsSeconds' && chaptersOnly ? (
                <PanelCells label="Chapters" value={timingValue(run, 'chaptersSeconds')} />
              ) : (
                <PanelCells label={label} value={timingValue(run, key)} />
              )}
              {key === 'assetsSeconds' && !chaptersOnly && (
                <PanelCells label="Chapters" value={timingValue(run, 'chaptersSeconds')} indent />
              )}
            </div>
          ))}
        </dl>
      </div>
      <div className="border-t border-border px-3 py-2 text-xs">
        <dl>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">FFmpeg</dt>
            <dd className="text-right tabular-nums">{timingValue(run, 'ffmpegSeconds')}</dd>
          </div>
        </dl>
        <p className="mt-1 text-muted-foreground">
          {chaptersOnly ? 'Counted within Chapters.' : 'Counted within the stages above.'} Includes all tasks and retries.
        </p>
      </div>
    </Panel>
  );
}

const FAILOVER_SLOT_LABELS = { 'llm-a': 'Provider A', 'llm-b': 'Provider B' } as const;

function failoverNote(run: EpisodeProcessingRun): string | null {
  const used = run.stats?.failover;
  if (!used) return null;
  const parts: string[] = used.llm.map((slot) => FAILOVER_SLOT_LABELS[slot]);
  if (used.whisper) parts.push('transcriber');
  return parts.length ? `Ran on failover: ${parts.join(', ')}` : null;
}

// What set a run apart from a plain auto run; shown in the expanded details, not the row.
function runNotes(run: EpisodeProcessingRun, feedType?: string): string[] {
  const s = run.stats;
  const mode = s?.mode;
  return [
    mode && mode !== 'auto'
      ? (mode === 'full' ? fullReprocessTitle(feedType, true) : reprocessModeLabel(mode))
      : null,
    s?.detectionSkipped ? 'No ad detection' : null,
    s?.verificationSkipped ? 'No verification' : null,
    s?.cueOnly ? 'Cue-only' : null,
    s?.transcriptionSkipped ? 'No transcript' : null,
    failoverNote(run),
  ].filter((n): n is string => !!n);
}

// "#N" alone keeps the row on one line; a run with notes gets an info button that toggles the row.
function RunNumber({ run, row }: { run: EpisodeProcessingRun; row?: RowToggle }) {
  const hasNotes = !!row && runNotes(run).length > 0;
  return (
    <span className="inline-flex items-center gap-0.5">
      #{run.runNumber}
      {hasNotes && (
        <button
          type="button"
          onClick={row.onToggle}
          aria-expanded={row.expanded}
          aria-label={`${row.expanded ? 'Hide' : 'Show'} notes for run #${run.runNumber}`}
          title="This run has notes"
          className={`-mr-1 inline-flex min-w-6 items-center justify-center rounded p-0.5 text-muted-foreground hover:text-foreground ${focusRing}`}
        >
          <Info className="w-3.5 h-3.5" aria-hidden="true" />
        </button>
      )}
    </span>
  );
}

function RunNotes({ run, feedType }: { run: EpisodeProcessingRun; feedType?: string }) {
  const notes = runNotes(run, feedType);
  if (!notes.length) return null;
  return (
    <Panel heading="Notes">
      <ul className="space-y-0.5 px-3 py-2 text-xs">
        {notes.map((n) => <li key={n}>{n}</li>)}
      </ul>
    </Panel>
  );
}

// Compact variant of thBase: py-2 replaces the recipe's py-3.
const HEADER_CLASS = thBase.replace('py-3', 'py-2');

interface Column {
  label: string;
  title?: string;
  titleFor?: (run: EpisodeProcessingRun) => string | undefined;
  // Header and cell centered so each value sits under its heading.
  center?: boolean;
  // Column width in rem; the table is fixed-layout and spreads spare width in proportion.
  width: number;
  // Short values that must not wrap in the table (dates, durations, money).
  nowrap?: boolean;
  render: (run: EpisodeProcessingRun, row?: RowToggle) => ReactNode;
}

// Single-value cells only; every breakdown lives in RunDetails.
const COLUMNS: Column[] = [
  {
    label: 'Run',
    width: 4.5,
    nowrap: true,
    render: (run, row) => <RunNumber run={run} row={row} />,
  },
  { label: 'When', width: 9.5, nowrap: true, render: (run) => formatDateTime(run.processedAt) },
  {
    label: 'Version',
    title: 'MinusPod version that made this run',
    center: true,
    width: 5,
    render: (run) => run.appVersion ?? '',
  },
  { label: 'Result', center: true, width: 5.75, render: (run, row) => <RunResult run={run} row={row} /> },
  {
    label: 'Run time',
    title: 'Wall-clock time for the whole run',
    center: true,
    width: 4.5,
    nowrap: true,
    render: runTime,
  },
  {
    label: 'Audio length',
    title: 'Length of the downloaded copy this run processed',
    titleFor: (run) => (run.stats?.transcriptSegments != null ? `${run.stats.transcriptSegments} transcript segments` : undefined),
    center: true,
    width: 4.75,
    nowrap: true,
    render: audioLength,
  },
  {
    label: 'Ads cut',
    title: 'Ads cut from the audio; held ads are listed in the run details',
    center: true,
    width: 4.5,
    nowrap: true,
    render: (run) => adsCut(run) ?? '-',
  },
  {
    label: 'Removed',
    title: 'How much shorter the episode got: original minus output length',
    center: true,
    width: 4.5,
    nowrap: true,
    render: removedSeconds,
  },
  {
    label: 'Tokens',
    title: 'Input plus output tokens',
    center: true,
    width: 5,
    nowrap: true,
    render: totalTokens,
  },
  { label: 'Cost', center: true, width: 6.25, nowrap: true, render: (run) => <RunCost run={run} compact /> },
];

const COLUMN = Object.fromEntries(COLUMNS.map((c) => [c.label, c])) as Record<string, Column>;

// "5 cut, 2m removed" under the card header; empty when the run has neither.
function cardSummary(run: EpisodeProcessingRun): string {
  const cut = adsCut(run);
  const removed = removedSeconds(run);
  return [cut != null ? `${cut} cut` : null, removed !== '-' ? `${removed} removed` : null].filter(Boolean).join(', ');
}

function runKey(run: EpisodeProcessingRun): string {
  return `${run.runNumber}-${run.processedAt}`;
}

function providerLabel(provider: string): string {
  return LLM_PROVIDER_LABELS[provider as LlmProvider] ?? provider;
}

// The "(pass N)" suffix only earns its place when the same phase ran in more
// than one pass; a phase that appears once reads as just its name.
function phaseLabel(phase: RunPhaseUsage, disambiguate: boolean): string {
  const base = sentenceCase(phase.phaseKey);
  return disambiguate && phase.invokingPass ? `${base} (pass ${phase.invokingPass})` : base;
}

// Stages the ledger tracks that a run can legitimately skip; a run missing
// one of these says why instead of just omitting the row. Review/chapters
// have no such run-level flag, so they only render when the ledger has them.
const SKIPPABLE_STAGES = ['detection', 'verification'] as const;

function missingStageReason(run: EpisodeProcessingRun, phaseKey: typeof SKIPPABLE_STAGES[number]): string {
  const skipped = phaseKey === 'detection' ? run.stats?.detectionSkipped : run.stats?.verificationSkipped;
  if (skipped) return 'Skipped';
  if (run.stats?.cueOnly) return 'Not applicable';
  return 'Unavailable';
}

function missingStages(run: EpisodeProcessingRun): { phaseKey: string; reason: string }[] {
  const phases = run.phases ?? [];
  return SKIPPABLE_STAGES
    .filter((key) => !phases.some((p) => p.phaseKey === key))
    .map((key) => ({ phaseKey: key, reason: missingStageReason(run, key) }));
}

// The breakdowns behind the collapsed summary; the card also lists the cells its collapsed view omits.
function RunDetails({ run, card }: { run: EpisodeProcessingRun; card?: boolean }) {
  const s = run.stats;
  const h = s?.stageHits;
  const m = s?.markers;
  const v = s?.verificationAdsCut;
  const dash = (n: number | null | undefined) => (n == null ? '-' : String(n));
  const list = (children: ReactNode) => (
    <div className="overflow-hidden px-3 text-xs"><dl className="-mb-px">{children}</dl></div>
  );
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Panel heading="Detection hits">
        {list(<>
          <PanelRow label="Fingerprint" value={dash(h?.fingerprint)} />
          <PanelRow label="Text" value={dash(h?.textPattern)} />
          <PanelRow label="Cross-fetch" value={dash(h?.differential)} />
          <PanelRow label="Transcript" value={dash(h?.transcriptDifferential)} />
          <PanelRow label="LLM" value={dash(h?.llm)} />
        </>)}
      </Panel>
      <Panel heading="Coverage and checks">
        {list(<>
          <PanelRow label="Windows" value={windowsAnswered(run)} title="Detection windows the LLM answered" />
          <PanelRow label="Gaps" value={transcriptDiffGaps(run)} title="Audio the publisher's transcript leaves out" />
          <PanelRow label="Match" value={transcriptDiffMatch(run)} title="How much of the episode the publisher's transcript matched" />
          <PanelRow label="Second scan" value={v == null ? '-' : v === 0 ? 'clean' : `${v} more cut`} title="Second scan of the output audio" />
        </>)}
      </Panel>
      <Panel heading="Ads and audio">
        {list(<>
          <PanelRow label="Cut" value={dash(adsCut(run))} />
          <PanelRow label="Held" value={dash(m?.held)} title="Held for review" />
          <PanelRow label="Kept" value={dash(m?.notCut)} />
          {card && <PanelRow label="Run time" value={runTime(run)} />}
          {card && <PanelRow label="Audio length" value={audioLength(run)} />}
          <PanelRow label="Removed" value={removedSeconds(run)} title="How much shorter the episode got: original minus output length" />
          <PanelRow label="File size" value={fileSizes(run)} title="Downloaded file size and the processed file size for this run" />
          <PanelRow
            label="Ad audio cut"
            value={s?.sourceSecondsRemoved != null ? formatElapsed(s.sourceSecondsRemoved) : '-'}
            title="Ad audio removed from the source; beeps inserted in its place count against Removed"
          />
        </>)}
      </Panel>
      <Panel heading="Tokens and cost">
        {list(<>
          <PanelRow label="Input" value={formatTokenCount(run.inputTokens)} />
          <PanelRow label="Output" value={formatTokenCount(run.outputTokens)} />
          <PanelRow label="Total" value={totalTokens(run)} />
          <PanelRow label="Cost" value={<RunCost run={run} />} />
        </>)}
      </Panel>
    </div>
  );
}

// Compact per-phase/model breakdown for a run's expanded row; a retry or fallback yields several model rows.
// layout: 'table' for the desktop row, 'cards' for the mobile stacked view (wraps instead of scrolling). Both
// callers stay mounted (CSS-gated); each renders only its own layout.
function PhaseBreakdown({ run, layout }: { run: EpisodeProcessingRun; layout: 'table' | 'cards' }) {
  if (!run.breakdownAvailable) {
    return <p className="text-xs text-muted-foreground py-1">Breakdown unavailable</p>;
  }
  const phases = run.phases ?? [];
  const phaseKeyCounts = phases.reduce<Record<string, number>>((acc, p) => {
    acc[p.phaseKey] = (acc[p.phaseKey] ?? 0) + 1;
    return acc;
  }, {});
  const hasCache = phases.some((p) => p.cacheReadTokens || p.cacheWriteTokens);
  const hasReasoning = phases.some((p) => p.reasoningTokens);
  const gaps = missingStages(run);
  const cellClass = 'py-1 pr-3';
  const modelTitle = (p: RunPhaseUsage) =>
    (p.returnedModel && p.returnedModel !== p.configuredModel ? `Configured as ${p.configuredModel}` : undefined);
  // Metrics after the Phase column, shared by the desktop table and the mobile
  // stacked cards so the two layouts can't drift. left = identity, right = numeric.
  const metrics: { label: string; align: 'left' | 'right'; render: (p: RunPhaseUsage) => ReactNode;
    title?: (p: RunPhaseUsage) => string | undefined }[] = [
    { label: 'Provider', align: 'left', render: (p) => providerLabel(p.provider) },
    { label: 'Model', align: 'left', render: (p) => p.returnedModel ?? p.configuredModel, title: modelTitle },
    { label: 'Input', align: 'right', render: (p) => formatTokenCount(p.inputTokens) },
    { label: 'Output', align: 'right', render: (p) => formatTokenCount(p.outputTokens) },
    ...(hasCache ? [{ label: 'Cache hit', align: 'right' as const,
      render: (p: RunPhaseUsage) => cacheHit(p.cacheReadTokens, p.cacheWriteTokens, p.inputTokens).text || '-',
      title: (p: RunPhaseUsage) => cacheHit(p.cacheReadTokens, p.cacheWriteTokens, p.inputTokens).title }] : []),
    ...(hasReasoning ? [{ label: 'Reasoning', align: 'right' as const,
      render: (p: RunPhaseUsage) => (p.reasoningTokens ? formatTokenCount(p.reasoningTokens) : '-') }] : []),
    { label: 'Cost', align: 'right', render: (p) => (p.costUsd == null ? 'Unknown' : formatCost(parseFloat(p.costUsd))) },
  ];
  const rowKey = (p: RunPhaseUsage, i: number) => `${p.phaseKey}-${p.invokingPass}-${p.configuredModel}-${i}`;
  const colClass = (m: typeof metrics[number], i: number) =>
    `${m.align === 'right' ? 'text-right' : 'text-left'} ${i === metrics.length - 1 ? 'py-1' : cellClass}`;

  if (layout === 'table') {
    return (
      <table className="w-full text-xs">
        <thead>
          <tr className="text-muted-foreground">
            <th className={`font-medium text-left ${cellClass}`}>Phase</th>
            {metrics.map((m, i) => (
              <th key={m.label} className={`font-medium ${colClass(m, i)}`}>
                {m.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {phases.map((p, i) => (
            <tr key={rowKey(p, i)} className="border-t border-border/40">
              <td className={cellClass}>{phaseLabel(p, phaseKeyCounts[p.phaseKey] > 1)}</td>
              {metrics.map((m, j) => (
                <td
                  key={m.label}
                  title={m.title?.(p)}
                  className={colClass(m, j)}
                >
                  {m.render(p)}
                </td>
              ))}
            </tr>
          ))}
          {gaps.map((g) => (
            <tr key={g.phaseKey} className="border-t border-border/40 text-muted-foreground">
              <td className={cellClass}>{sentenceCase(g.phaseKey)}</td>
              <td className="py-1" colSpan={metrics.length}>{g.reason}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  return (
    <div className="space-y-2">
      {phases.map((p, i) => (
          <div key={rowKey(p, i)} className="rounded border border-border/40 p-2 text-xs">
            <div className="font-medium mb-1">{phaseLabel(p, phaseKeyCounts[p.phaseKey] > 1)}</div>
            <dl className="space-y-0.5">
              {metrics.map((m) => (
                <div key={m.label} className="flex justify-between gap-2">
                  <dt className="text-muted-foreground shrink-0">{m.label}</dt>
                  <dd className="text-right break-all" title={m.title?.(p)}>{m.render(p)}</dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
        {gaps.map((g) => (
          <div key={g.phaseKey} className="rounded border border-border/40 p-2 text-xs flex justify-between gap-2 text-muted-foreground">
            <span className="font-medium">{sentenceCase(g.phaseKey)}</span>
            <span>{g.reason}</span>
          </div>
        ))}
    </div>
  );
}

// Shared by the desktop table cell and the mobile card so the toggle's
// label logic can't drift between the two layouts.
function PhaseDisclosureButton({
  run, expanded, onToggle, showLabel,
}: { run: EpisodeProcessingRun; expanded: boolean; onToggle: () => void; showLabel?: boolean }) {
  const label = `${expanded ? 'Hide' : 'Show'} details for run #${run.runNumber}`;
  return (
    <DisclosureButton
      expanded={expanded}
      onToggle={onToggle}
      label={label}
      showLabel={showLabel}
    />
  );
}

function ProcessingRunsTable({ runs, rssDuration, feedType }: ProcessingRunsTableProps) {
  const note = rssDeltaNote(runs, rssDuration);
  const [expandedRuns, setExpandedRuns] = useState<Set<string>>(new Set());
  const toggleExpanded = (key: string) => setExpandedRuns((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <div>
      {note && <p className="text-sm text-muted-foreground mb-3">{note}</p>}

      <div role="region" aria-label="Processing runs; scroll for more columns" tabIndex={0} className="hidden lg:block overflow-x-auto" style={{ containerType: 'inline-size' }}>
        <table className="w-full table-fixed text-sm tabular-nums">
          <colgroup>
            <col style={{ width: '2.5rem' }} />
            {COLUMNS.map((col) => <col key={col.label} style={{ width: `${col.width}rem` }} />)}
          </colgroup>
          <thead className={tableHead}>
            <tr>
              <th className={HEADER_CLASS} aria-hidden="true" />
              {COLUMNS.map((col) => (
                <th
                  key={col.label}
                  title={col.title}
                  className={`${HEADER_CLASS} ${col.center ? 'px-1.5 text-center' : 'px-2 text-left'}`}
                >
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => {
              const key = runKey(run);
              const expanded = expandedRuns.has(key);
              return (
                <Fragment key={key}>
                  <tr className="border-b border-border/50 last:border-b-0">
                    <td className="py-2 pl-2">
                      <PhaseDisclosureButton run={run} expanded={expanded} onToggle={() => toggleExpanded(key)} />
                    </td>
                    {COLUMNS.map((col) => (
                      <td
                        key={col.label}
                        title={col.titleFor?.(run)}
                        className={`py-2 ${col.center ? 'px-1.5 text-center' : 'px-2'}${col.nowrap ? ' whitespace-nowrap' : ''}`}
                      >
                        {col.render(run, { expanded, onToggle: () => toggleExpanded(key) })}
                      </td>
                    ))}
                  </tr>
                  {expanded && (
                    <tr className="border-b border-border/50 last:border-b-0 bg-muted/20">
                      <td colSpan={COLUMNS.length + 1} className="space-y-3 p-3">
                        <RunResultDetails run={run} />
                        <RunNotes run={run} feedType={feedType} />
                        <RunDetails run={run} />
                        <Panel heading="Usage by phase">
                          <div role="region" aria-label="Run phase details" tabIndex={0} className="overflow-x-auto px-3 py-1">
                            <PhaseBreakdown run={run} layout="table" />
                          </div>
                        </Panel>
                        <TimingBreakdown run={run} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="lg:hidden space-y-3">
        {runs.map((run) => {
          const key = runKey(run);
          const expanded = expandedRuns.has(key);
          const summary = cardSummary(run);
          return (
            <div key={key} className="bg-card border border-border rounded-lg p-4 text-sm">
              <div className="flex items-center justify-between gap-2 mb-2 font-medium">
                <span>{COLUMN.Run.render(run, { expanded, onToggle: () => toggleExpanded(key) })}</span>
                <span>{COLUMN.Result.render(run, { expanded, onToggle: () => toggleExpanded(key) })}</span>
              </div>
              <p className="text-xs text-muted-foreground">
                {[COLUMN.When.render(run), run.appVersion ? `v${run.appVersion}` : null].filter(Boolean).join(', ')}
              </p>
              {summary && <p className="text-xs text-muted-foreground">{summary}</p>}
              <div className="mt-2">
                <PhaseDisclosureButton run={run} expanded={expanded} onToggle={() => toggleExpanded(key)} showLabel />
              </div>
              {expanded && (
                <div className="mt-3 space-y-3">
                  <RunResultDetails run={run} />
                  <RunNotes run={run} feedType={feedType} />
                  <RunDetails run={run} card />
                  <Panel heading="Usage by phase">
                    <div className="p-2"><PhaseBreakdown run={run} layout="cards" /></div>
                  </Panel>
                  <TimingBreakdown run={run} />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default ProcessingRunsTable;
