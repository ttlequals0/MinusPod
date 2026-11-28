import { Fragment, ReactNode, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { EpisodeProcessingRun, LLM_PROVIDER_LABELS, LlmProvider, ProcessingRunTimings, RunPhaseUsage } from '../api/types';
import { cacheHit, formatCost, formatDateTime, formatElapsed, formatPercent, formatTokenCount, sentenceCase } from '../utils/format';
import DisclosureButton from './DisclosureButton';
import CopyButton from './CopyButton';
import CostAmount from './CostAmount';
import StatusBadge from './StatusBadge';
import { focusRing } from './fieldStyles';
import { badgeBase, tint } from './badgeStyles';
import { tableHead, thBase } from './tableStyles';

interface ProcessingRunsTableProps {
  runs: EpisodeProcessingRun[];
  // Feed-declared episode duration (itunes:duration), for the DAI note.
  rssDuration?: number | null;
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
  return `The latest downloaded copy is ${formatElapsed(Math.abs(delta))} ${direction} ` +
    'than the duration the feed declares. Dynamically inserted ad loads vary per download.';
}

// A run total with unpriced phase rows behind it reads as a floor, not as
// the full bill.
function RunCost({ run }: { run: EpisodeProcessingRun }) {
  const unpriced = (run.phases ?? []).filter((p) => p.costUsd == null).length;
  return <CostAmount amount={run.llmCost} unpricedCount={unpriced} unit="phase group" />;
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
      <div className="mb-3 whitespace-normal break-words rounded border border-destructive/40 bg-destructive/10 p-2 text-xs text-destructive">
        <p className="font-medium">Run failed</p>
        <p className="mt-1">{run.errorMessage}</p>
        <CopyButton text={run.errorMessage} label="Copy error" copiedLabel="Error copied" />
      </div>
    );
  }
  if (kind === 'warning') {
    return (
      <div className="mb-3 whitespace-normal break-words rounded border border-warning/40 bg-warning/10 p-2 text-xs">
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

function TimingRow({ label, value, className = '' }: { label: string; value: string; className?: string }) {
  return (
    <div className={`flex justify-between gap-3 ${className}`.trim()}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right">{value}</dd>
    </div>
  );
}

// Chapters runs inside Assets and FFmpeg is summed across stages, so both are listed apart.
function TimingBreakdown({ run }: { run: EpisodeProcessingRun }) {
  if (!run.stats?.timings) {
    return <p className="mt-3 border-t border-border/40 pt-2 text-xs text-muted-foreground">Timing unavailable for this run</p>;
  }
  const chaptersOnly = run.stats.mode === 'chapters';
  const stages = TIMING_STAGES.filter(
    ([key]) => key !== 'sponsorblockSeconds' || run.stats?.timings?.sponsorblockSeconds != null,
  );
  return (
    <div className="mt-3 w-full border-t border-border/40 pt-2 sm:w-[calc(100cqw-1.5rem)]">
      <h4 className="text-xs font-medium text-muted-foreground">Elapsed by stage</h4>
      <dl className="mt-2 grid grid-cols-1 gap-x-6 gap-y-1 text-xs tabular-nums sm:grid-cols-2 lg:grid-cols-3">
        {stages.map(([key, label]) => (
          <div key={key}>
            {key === 'assetsSeconds' && chaptersOnly ? (
              <TimingRow label="Chapters" value={timingValue(run, 'chaptersSeconds')} />
            ) : (
              <TimingRow label={label} value={timingValue(run, key)} />
            )}
            {key === 'assetsSeconds' && !chaptersOnly && (
              <TimingRow label="Chapters" value={timingValue(run, 'chaptersSeconds')} className="pl-3" />
            )}
          </div>
        ))}
      </dl>
      <div className="mt-2 border-t border-border/40 pt-2 text-xs">
        <dl className="tabular-nums">
          <TimingRow label="FFmpeg" value={timingValue(run, 'ffmpegSeconds')} />
        </dl>
        <p className="mt-1 text-muted-foreground">
          {chaptersOnly ? 'Counted within Chapters.' : 'Counted within the stages above.'} Includes all tasks and retries.
        </p>
      </div>
    </div>
  );
}

const FAILOVER_SLOT_LABELS = { 'llm-a': 'Provider A', 'llm-b': 'Provider B' } as const;

function failoverNote(run: EpisodeProcessingRun): string | null {
  const used = run.stats?.failover;
  if (!used) return null;
  const parts: string[] = used.llm.map((slot) => FAILOVER_SLOT_LABELS[slot]);
  if (used.whisper) parts.push('transcriber');
  return parts.length ? `ran on failover: ${parts.join(', ')}` : null;
}

// Compact variant of thBase: py-2 replaces the recipe's py-3.
const HEADER_CLASS = `${thBase.replace('py-3', 'py-2')} pr-3`;

interface Column {
  label: string;
  title?: string;
  titleFor?: (run: EpisodeProcessingRun) => string | undefined;
  // Right-aligned tabular figures; the header aligns the same way.
  numeric?: boolean;
  // Short values that must not wrap in the table (dates, durations, versions, money).
  nowrap?: boolean;
  render: (run: EpisodeProcessingRun, row?: RowToggle) => ReactNode;
}

// Single-value cells only; every breakdown lives in RunDetails.
const COLUMNS: Column[] = [
  {
    label: 'Run',
    render: (run) => {
      const s = run.stats;
      const mode = s?.mode === 'chapters' ? 'Chapter regeneration' : s?.mode;
      const notes = [
        mode && mode !== 'auto' ? mode : null,
        s?.detectionSkipped ? 'no ad detection' : null,
        s?.verificationSkipped ? 'no verification' : null,
        s?.cueOnly ? 'cue-only' : null,
        s?.transcriptionSkipped ? 'no transcript' : null,
        failoverNote(run),
      ].filter(Boolean);
      return (
        <>
          #{run.runNumber}
          {notes.map((n) => <span key={n} className="text-muted-foreground"> ({n})</span>)}
        </>
      );
    },
  },
  { label: 'When', nowrap: true, render: (run) => formatDateTime(run.processedAt) },
  {
    label: 'Version',
    title: 'MinusPod version that made this run',
    nowrap: true,
    render: (run) => run.appVersion ?? '',
  },
  { label: 'Result', render: (run, row) => <RunResult run={run} row={row} /> },
  {
    label: 'Run time',
    title: 'Wall-clock time for the whole run',
    numeric: true,
    nowrap: true,
    render: (run) => (run.processingDurationSeconds != null
      ? formatElapsed(run.processingDurationSeconds) : '-'),
  },
  {
    label: 'Audio length',
    title: 'Length of the downloaded copy this run processed',
    titleFor: (run) => (run.stats?.transcriptSegments != null ? `${run.stats.transcriptSegments} transcript segments` : undefined),
    numeric: true,
    nowrap: true,
    render: (run) => (run.stats?.downloadedDuration ? formatElapsed(run.stats.downloadedDuration) : '-'),
  },
  {
    label: 'Ads',
    title: 'Ads cut from the audio; held ads wait for review',
    numeric: true,
    nowrap: true,
    render: (run) => {
      const cut = adsCut(run);
      if (cut == null) return '-';
      const held = run.stats?.markers?.held ?? 0;
      return (
        <>
          {cut} cut
          {held > 0 && <span className="text-muted-foreground"> +{held} held</span>}
        </>
      );
    },
  },
  {
    label: 'Removed',
    title: 'How much shorter the episode got: original minus output length',
    numeric: true,
    nowrap: true,
    render: removedSeconds,
  },
  {
    label: 'Tokens',
    title: 'Input plus output tokens',
    numeric: true,
    nowrap: true,
    render: totalTokens,
  },
  { label: 'Cost', numeric: true, nowrap: true, render: (run) => <RunCost run={run} /> },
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

function DetailItem({ label, value, title }: { label: string; value: ReactNode; title?: string }) {
  return (
    <div>
      <dt className="text-muted-foreground" title={title}>{label}</dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  );
}

function DetailGroup({ heading, children }: { heading: string; children: ReactNode }) {
  return (
    <section aria-label={heading}>
      <h4 className="text-xs font-medium text-muted-foreground">{heading}</h4>
      <dl className="mt-1 grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-4">{children}</dl>
    </section>
  );
}

// The breakdowns behind the collapsed summary; the card also lists the cells its collapsed view omits.
function RunDetails({ run, card }: { run: EpisodeProcessingRun; card?: boolean }) {
  const s = run.stats;
  const h = s?.stageHits;
  const m = s?.markers;
  const v = s?.verificationAdsCut;
  const dash = (n: number | null | undefined) => (n == null ? '-' : String(n));
  const chapters = s?.mode === 'chapters';
  return (
    <div className="mb-3 grid gap-x-8 gap-y-3 lg:grid-cols-2">
      <DetailGroup heading="Detection stages">
        <DetailItem label="Windows" value={windowsAnswered(run)} title="Detection windows the LLM answered" />
        <DetailItem label="Fingerprint" value={dash(h?.fingerprint)} />
        <DetailItem label="Text" value={dash(h?.textPattern)} />
        <DetailItem label="Cross-fetch" value={dash(h?.differential)} />
        <DetailItem label="Transcript" value={dash(h?.transcriptDifferential)} />
        <DetailItem label="LLM" value={dash(h?.llm)} />
        <DetailItem label="Gaps" value={transcriptDiffGaps(run)} title="Audio the publisher's transcript leaves out" />
        <DetailItem label="Match" value={transcriptDiffMatch(run)} title="How much of the episode the publisher's transcript matched" />
      </DetailGroup>
      <DetailGroup heading="Ads">
        <DetailItem label="Cut" value={chapters ? '-' : dash(m?.cut ?? run.adsDetected)} />
        <DetailItem label="Held" value={dash(m?.held)} title="Held for review" />
        <DetailItem label="Kept" value={dash(m?.notCut)} />
        <DetailItem label="Second scan" value={v == null ? '-' : v === 0 ? 'clean' : `${v} more cut`} title="Second scan of the output audio" />
      </DetailGroup>
      <DetailGroup heading="Audio">
        {card && <DetailItem label="Run time" value={run.processingDurationSeconds != null ? formatElapsed(run.processingDurationSeconds) : '-'} />}
        {card && <DetailItem label="Audio length" value={s?.downloadedDuration ? formatElapsed(s.downloadedDuration) : '-'} />}
        <DetailItem label="Removed" value={removedSeconds(run)} title="How much shorter the episode got: original minus output length" />
        <DetailItem
          label="Ad audio cut"
          value={s?.sourceSecondsRemoved != null ? formatElapsed(s.sourceSecondsRemoved) : '-'}
          title="Ad audio removed from the source; beeps inserted in its place count against Removed"
        />
      </DetailGroup>
      <DetailGroup heading="Token use">
        <DetailItem label="Total" value={totalTokens(run)} />
        <DetailItem label="Input" value={formatTokenCount(run.inputTokens)} />
        <DetailItem label="Output" value={formatTokenCount(run.outputTokens)} />
        {card && <DetailItem label="Cost" value={<RunCost run={run} />} />}
      </DetailGroup>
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

function ProcessingRunsTable({ runs, rssDuration }: ProcessingRunsTableProps) {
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
        <table className="w-full text-sm tabular-nums">
          <thead className={tableHead}>
            <tr>
              <th className={`${HEADER_CLASS} w-6`} aria-hidden="true" />
              {COLUMNS.map((col, i) => (
                <th
                  key={col.label}
                  title={col.title}
                  className={`${i === COLUMNS.length - 1 ? `${HEADER_CLASS} pr-0` : HEADER_CLASS} ${col.numeric ? 'text-right' : 'text-left'}`}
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
                    <td className="py-2 pr-2">
                      <PhaseDisclosureButton run={run} expanded={expanded} onToggle={() => toggleExpanded(key)} />
                    </td>
                    {COLUMNS.map((col, i) => (
                      <td
                        key={col.label}
                        title={col.titleFor?.(run)}
                        className={`${i === COLUMNS.length - 1 ? 'py-2' : 'py-2 pr-3'}${col.nowrap ? ' whitespace-nowrap' : ''}${col.numeric ? ' text-right' : ''}`}
                      >
                        {col.render(run, { expanded, onToggle: () => toggleExpanded(key) })}
                      </td>
                    ))}
                  </tr>
                  {expanded && (
                    <tr className="border-b border-border/50 last:border-b-0 bg-muted/20">
                      <td colSpan={COLUMNS.length + 1} className="py-2 px-3">
                        <div className="max-w-3xl"><RunResultDetails run={run} /></div>
                        <RunDetails run={run} />
                        <div role="region" aria-label="Run phase details" tabIndex={0} className="overflow-x-auto">
                          <PhaseBreakdown run={run} layout="table" />
                        </div>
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
          return (
            <div key={key} className="bg-card border border-border rounded-lg p-4 text-sm">
              <div className="flex items-center justify-between gap-2 mb-2 font-medium">
                <span>{COLUMN.Run.render(run)}</span>
                <span>{COLUMN.Result.render(run, { expanded, onToggle: () => toggleExpanded(key) })}</span>
              </div>
              <p className="text-xs text-muted-foreground">
                {[COLUMN.When.render(run), run.appVersion ? `v${run.appVersion}` : null].filter(Boolean).join(', ')}
              </p>
              {cardSummary(run) && <p className="text-xs text-muted-foreground">{cardSummary(run)}</p>}
              <div className="mt-2">
                <PhaseDisclosureButton run={run} expanded={expanded} onToggle={() => toggleExpanded(key)} showLabel />
              </div>
              {expanded && (
                <div className="mt-2">
                  <RunResultDetails run={run} />
                  <RunDetails run={run} card />
                  <PhaseBreakdown run={run} layout="cards" />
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
