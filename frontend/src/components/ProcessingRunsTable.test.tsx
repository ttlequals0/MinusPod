import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ProcessingRunsTable from './ProcessingRunsTable';
import type { EpisodeProcessingRun } from '../api/types';
import { formatElapsed as formatDuration } from '../utils/format';

const statsRun: EpisodeProcessingRun = {
  runNumber: 2,
  processedAt: '2026-07-14T07:36:34Z',
  status: 'completed',
  adsDetected: 6,
  processingDurationSeconds: 735,
  errorMessage: null,
  inputTokens: 71139,
  outputTokens: 4121,
  llmCost: 0.423089,
  stats: {
    mode: 'reprocess',
    downloadedDuration: 3305.7,
    transcriptSegments: 132,
    windows: { total: 7, failed: 0 },
    stageHits: { fingerprint: 0, textPattern: 3, differential: 11, llm: 11 },
    detected: 12,
    markers: { cut: 6, held: 4, notCut: 5 },
    verificationAdsCut: 0,
    secondsRemoved: 609,
    timings: {
      downloadSeconds: 42,
      transcriptionSeconds: 180,
      cutSeconds: 8,
      ffmpegSeconds: 12,
    },
  },
};

const legacyRun: EpisodeProcessingRun = {
  runNumber: 1,
  processedAt: '2026-07-14T07:22:04Z',
  status: 'completed',
  adsDetected: 1,
  processingDurationSeconds: 504,
  errorMessage: null,
  inputTokens: 55747,
  outputTokens: 887,
  llmCost: 0.264646,
  stats: null,
};

const skipDetectionRun: EpisodeProcessingRun = {
  runNumber: 3,
  processedAt: '2026-07-17T10:00:00Z',
  status: 'completed',
  adsDetected: 0,
  processingDurationSeconds: 120,
  errorMessage: null,
  inputTokens: 0,
  outputTokens: 0,
  llmCost: 0,
  stats: {
    mode: 'auto',
    detectionSkipped: true,
    downloadedDuration: 3305.7,
    transcriptSegments: 132,
    markers: { cut: 0, held: 0, notCut: 0 },
    secondsRemoved: 0,
  },
};

const skipVerificationRun: EpisodeProcessingRun = {
  ...skipDetectionRun,
  runNumber: 4,
  stats: {
    mode: 'auto',
    verificationSkipped: true,
    downloadedDuration: 3305.7,
    transcriptSegments: 132,
    timings: { verificationSeconds: 0.01, ffmpegSeconds: 0 },
    markers: { cut: 3, held: 0, notCut: 1 },
    secondsRemoved: 180,
  },
};

const cueOnlyRun: EpisodeProcessingRun = {
  ...skipDetectionRun,
  runNumber: 5,
  stats: {
    mode: 'auto',
    cueOnly: true,
    transcriptionSkipped: true,
    downloadedDuration: 3305.7,
    markers: { cut: 2, held: 0, notCut: 0 },
    secondsRemoved: 120,
  },
};

const phaseRun: EpisodeProcessingRun = {
  runNumber: 6,
  processedAt: '2026-08-01T00:00:00Z',
  status: 'completed',
  adsDetected: 2,
  processingDurationSeconds: 300,
  errorMessage: null,
  inputTokens: 5000,
  outputTokens: 800,
  llmCost: 0.05,
  stats: null,
  breakdownAvailable: true,
  phases: [
    {
      phaseKey: 'detection', invokingPass: 1, provider: 'anthropic',
      configuredModel: 'claude-3-5-sonnet', returnedModel: 'claude-3-5-sonnet',
      inputTokens: 3000, outputTokens: 500, cacheReadTokens: 1500, cacheWriteTokens: 0,
      reasoningTokens: 0, costUsd: '0.03', costSource: 'provider_reported',
    },
    {
      phaseKey: 'verification', invokingPass: 2, provider: 'openrouter',
      configuredModel: 'gpt-4o-mini', returnedModel: null,
      inputTokens: 2000, outputTokens: 300, cacheReadTokens: 0, cacheWriteTokens: 0,
      reasoningTokens: 0, costUsd: '0.02', costSource: 'estimated',
    },
  ],
};

const retryPhaseRun: EpisodeProcessingRun = {
  ...phaseRun,
  runNumber: 7,
  phases: [
    {
      phaseKey: 'detection', invokingPass: 1, provider: 'anthropic',
      configuredModel: 'claude-3-5-sonnet', returnedModel: null,
      inputTokens: 1000, outputTokens: 100, cacheReadTokens: 0, cacheWriteTokens: 0,
      reasoningTokens: 0, costUsd: null, costSource: 'unknown',
    },
    {
      phaseKey: 'detection', invokingPass: 1, provider: 'anthropic',
      configuredModel: 'claude-3-haiku', returnedModel: 'claude-3-haiku-20240307',
      inputTokens: 900, outputTokens: 90, cacheReadTokens: 0, cacheWriteTokens: 0,
      reasoningTokens: 0, costUsd: '0.01', costSource: 'provider_reported',
    },
  ],
};

// Every run renders twice: the desktop table and the mobile card stack.
// Scope assertions to the table so a match is unambiguous.
function renderTable(runs: EpisodeProcessingRun[], rssDuration?: number) {
  const { container } = render(<ProcessingRunsTable runs={runs} rssDuration={rssDuration} />);
  return within(container.querySelector('table') as HTMLTableElement);
}

// Compound cells split into nowrap spans, so match the whole cell text.
const cellText = (text: string) => (_: string, el: Element | null) => el?.tagName === 'TD' && el.textContent === text;

describe('ProcessingRunsTable', () => {
  it('renders full stats for a run with a blob', () => {
    const table = renderTable([statsRun]);
    expect(table.getByText(/#2/)).toBeTruthy();
    expect(table.getByText('(reprocess)')).toBeTruthy();
    expect(table.getByText('7/7')).toBeTruthy();
    expect(table.getByText(cellText('0 fingerprint / 3 text / 11 cross-fetch / 11 LLM'))).toBeTruthy();
    expect(table.getByText(cellText('6 cut / 4 held / 5 kept'))).toBeTruthy();
    expect(table.getByText('clean')).toBeTruthy();
  });

  it('labels chapter regeneration runs without exposing the raw mode', () => {
    const chapterRun = { ...statsRun, stats: { ...statsRun.stats!, mode: 'chapters' } };
    const table = renderTable([chapterRun]);
    expect(table.getByText('(Chapter regeneration)')).toBeTruthy();
    expect(table.queryByText('(chapters)')).toBeNull();
    const row = table.getByText('(Chapter regeneration)').closest('tr');
    expect(row?.querySelectorAll('td')[9].textContent).toBe('-');
  });

  it('marks non-chapter timing stages as not applicable for chapter regeneration', () => {
    const chapterRun: EpisodeProcessingRun = {
      ...statsRun,
      runNumber: 9,
      stats: { mode: 'chapters', timings: { chaptersSeconds: 12, ffmpegSeconds: 2 } },
    };
    const table = renderTable([chapterRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #9/i }));
    expect(table.getByText('Detection').nextSibling?.textContent).toBe('Not applicable');
    expect(table.getByText('Chapters').nextSibling?.textContent).toBe('12s');
    expect(table.getByText('FFmpeg').nextSibling?.textContent).toBe('2s');
  });

  it('shows the source time cut next to the net time when beeps were inserted', () => {
    const beepRun = {
      ...statsRun,
      stats: { ...statsRun.stats, secondsRemoved: 589, sourceSecondsRemoved: 609, replacementSecondsAdded: 20 },
    };
    expect(renderTable([beepRun]).getByText(`${formatDuration(589)} (${formatDuration(609)} cut)`)).toBeTruthy();
    expect(renderTable([statsRun]).getByText(formatDuration(609))).toBeTruthy();
  });

  it('falls back to basic columns for runs without a blob', () => {
    const table = renderTable([legacyRun]);
    expect(table.getByText('#1')).toBeTruthy();
    expect(table.getByText('1 cut')).toBeTruthy();
    // Audio length, Windows, Stage hits, Transcript diff, Removed, Second scan all dash out.
    expect(table.getAllByText('-')).toHaveLength(6);
  });

  it('shows the version a run was made with, and nothing for an older run', () => {
    const { container } = render(
      <ProcessingRunsTable runs={[{ ...statsRun, appVersion: '2.103.0' }, { ...legacyRun, appVersion: null }]} />,
    );
    const table = within(container.querySelector('table') as HTMLTableElement);
    expect(table.getByRole('columnheader', { name: 'Version' })).toBeTruthy();
    expect(table.getByText('2.103.0')).toBeTruthy();
    const cards = within(container.querySelector('.lg\\:hidden') as HTMLElement);
    expect(cards.getAllByText(/v2\.103\.0/)).toHaveLength(1);
    expect(cards.queryByText('Version')).toBeNull();
  });

  it('writes a plain-text card summary even when the run has no date', () => {
    const { container } = render(
      <ProcessingRunsTable runs={[{ ...statsRun, processedAt: '', appVersion: '2.103.0' }]} />,
    );
    const cards = within(container.querySelector('.lg\\:hidden') as HTMLElement);
    expect(cards.getByText('-, v2.103.0')).toBeTruthy();
    expect(container.textContent).not.toContain('[object Object]');
  });

  it('lists Chapters as a top-level row without Assets for chapter regeneration', () => {
    const chapterRun: EpisodeProcessingRun = {
      ...statsRun,
      runNumber: 9,
      stats: { mode: 'chapters', timings: { chaptersSeconds: 12, ffmpegSeconds: 2 } },
    };
    const table = renderTable([chapterRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #9/i }));
    const chapters = table.getByText('Chapters');
    expect(chapters.nextSibling?.textContent).toBe('12s');
    expect(chapters.parentElement?.className).not.toContain('pl-3');
    expect(table.queryByText('Assets')).toBeNull();
  });

  it('shows elapsed stage timings when the run has them', () => {
    const table = renderTable([statsRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #2/i }));
    expect(table.getByText('Elapsed by stage')).toBeTruthy();
    expect(table.getByText('Elapsed by stage').parentElement?.className).toContain('sm:w-[calc(100cqw-1.5rem)]');
    expect(table.queryByText(/Stage times may overlap/)).toBeNull();
    expect(table.getByText('Counted within the stages above. Includes all tasks and retries.')).toBeTruthy();
    expect(table.getByText('FFmpeg').nextSibling?.textContent).toBe('12s');
    const assets = table.getByText('Assets');
    const chapters = table.getByText('Chapters');
    expect(chapters.closest('dl')).toBe(assets.closest('dl'));
    expect(assets.parentElement?.parentElement).toBe(chapters.parentElement?.parentElement);
    expect(table.getByText('FFmpeg').closest('dl')).not.toBe(assets.closest('dl'));
    expect(table.getByText('42s')).toBeTruthy();
    expect(table.getByText('12s')).toBeTruthy();
    expect(table.getAllByText('Unavailable').length).toBeGreaterThan(0);
  });

  it('labels an explicitly disabled normalization pass as skipped', () => {
    const run = {
      ...statsRun,
      stats: { ...statsRun.stats, normalizationSkipped: true },
    };
    const table = renderTable([run]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #2/i }));
    expect(table.getByText('Skipped')).toBeTruthy();
  });

  it('shows the Chapters row with a value, and Unavailable when absent', () => {
    const withChapters: EpisodeProcessingRun = {
      ...statsRun,
      runNumber: 8,
      stats: {
        ...statsRun.stats!,
        timings: { ...statsRun.stats!.timings, chaptersSeconds: 5 },
      },
    };
    const withValue = renderTable([withChapters]);
    fireEvent.click(withValue.getByRole('button', { name: /show details for run #8/i }));
    expect(withValue.getByText('Chapters').nextSibling?.textContent).toBe('5s');

    const withoutValue = renderTable([statsRun]);
    fireEvent.click(withoutValue.getByRole('button', { name: /show details for run #2/i }));
    expect(withoutValue.getByText('Chapters').nextSibling?.textContent).toBe('Unavailable');
  });

  it('shows the SponsorBlock lookup row only when the run recorded it', () => {
    const withLookup: EpisodeProcessingRun = {
      ...statsRun,
      runNumber: 9,
      stats: {
        ...statsRun.stats!,
        timings: { ...statsRun.stats!.timings, sponsorblockSeconds: 2 },
      },
    };
    const present = renderTable([withLookup]);
    fireEvent.click(present.getByRole('button', { name: /show details for run #9/i }));
    expect(present.getByText('SponsorBlock lookup').nextSibling?.textContent).toBe('2s');

    const absent = renderTable([statsRun]);
    fireEvent.click(absent.getByRole('button', { name: /show details for run #2/i }));
    expect(absent.queryByText('SponsorBlock lookup')).toBeNull();
  });

  it('labels audio analysis as skipped on a marks-only run', () => {
    const run: EpisodeProcessingRun = {
      ...statsRun,
      stats: { ...statsRun.stats!, audioAnalysisSkipped: true },
    };
    const table = renderTable([run]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #2/i }));
    expect(table.getByText('Audio analysis').nextSibling?.textContent).toBe('Skipped');
  });

  it('marks a skip-detection run instead of showing zero stage hits', () => {
    const table = renderTable([skipDetectionRun]);
    expect(table.getByText('(no ad detection)')).toBeTruthy();
    expect(table.getByText(cellText('0 cut / 0 held / 0 kept'))).toBeTruthy();
    // Windows, Stage hits, Second scan dash out: those stages never ran.
    expect(table.queryByText(/fingerprint/)).toBeNull();
    expect(table.queryByText('clean')).toBeNull();
  });

  it('marks a skip-verification run instead of showing a clean second scan', () => {
    const table = renderTable([skipVerificationRun]);
    expect(table.getByText('(no verification)')).toBeTruthy();
    expect(table.getByText(cellText('3 cut / 0 held / 1 kept'))).toBeTruthy();
    expect(table.queryByText('clean')).toBeNull();
    fireEvent.click(table.getByRole('button', { name: /show details for run #4/i }));
    expect(table.getByText('Skipped')).toBeTruthy();
    expect(table.getByText('0s')).toBeTruthy();
  });

  it('marks a cue-only run with no transcript', () => {
    const table = renderTable([cueOnlyRun]);
    expect(table.getByText('(cue-only)')).toBeTruthy();
    expect(table.getByText('(no transcript)')).toBeTruthy();
  });

  it('notes which targets ran on failover', () => {
    const table = renderTable([{
      ...statsRun,
      stats: { ...statsRun.stats, failover: { llm: ['llm-a'], whisper: true } },
    }]);
    expect(table.getByText('(ran on failover: Provider A, transcriber)')).toBeTruthy();
  });

  it('notes a large gap between downloaded and declared duration', () => {
    render(<ProcessingRunsTable runs={[statsRun]} rssDuration={2784} />);
    expect(screen.getByText(/longer\s+than the duration the feed declares/)).toBeTruthy();
  });

  it('omits the note when durations agree', () => {
    render(<ProcessingRunsTable runs={[statsRun]} rssDuration={3300} />);
    expect(screen.queryByText(/the duration the feed declares/)).toBeNull();
  });
});

describe('ProcessingRunsTable: phase breakdown', () => {
  it('is collapsed by default', () => {
    const table = renderTable([phaseRun]);
    expect(table.queryByText('Detection')).toBeNull();
  });

  it('expands to show a provider/model row per phase, no pass suffix when unique', () => {
    const table = renderTable([phaseRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #6/i }));
    // Each phase appears once in this run, so the "(pass N)" suffix is omitted.
    expect(table.getByText('Detection')).toBeTruthy();
    expect(table.getByText('50%')).toBeTruthy();
    expect(table.queryByText(/ r \//)).toBeNull();
    expect(table.getByText('Verification')).toBeTruthy();
    expect(table.queryByText('Detection (pass 1)')).toBeNull();
    expect(table.queryByText('Verification (pass 2)')).toBeNull();
    expect(table.getByText('Anthropic')).toBeTruthy();
    expect(table.getByText('OpenRouter')).toBeTruthy();
    expect(table.getByText('claude-3-5-sonnet')).toBeTruthy();
    expect(table.getByText('gpt-4o-mini')).toBeTruthy();
  });

  it('shows every model row for a phase retried with a fallback model', () => {
    const table = renderTable([retryPhaseRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #7/i }));
    expect(table.getAllByText('Detection (pass 1)')).toHaveLength(2);
    expect(table.getByText('claude-3-5-sonnet')).toBeTruthy();
    expect(table.getByText('claude-3-haiku-20240307')).toBeTruthy();
    // First model row's cost is unknown; the fallback's is known.
    expect(table.getByText('Unknown')).toBeTruthy();
    expect(table.getByText('$0.0100')).toBeTruthy();
  });

  it('shows "Breakdown unavailable" for a legacy run with no ledger data', () => {
    const table = renderTable([legacyRun]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #1/i }));
    expect(table.getByText('Breakdown unavailable')).toBeTruthy();
    expect(table.getByText('Timing unavailable for this run')).toBeTruthy();
  });
});

describe('ProcessingRunsTable: transcript diff', () => {
  const withDiff = (transcriptDiff: NonNullable<EpisodeProcessingRun['stats']>['transcriptDiff']) => ({
    ...statsRun,
    stats: {
      ...statsRun.stats!,
      stageHits: { ...statsRun.stats!.stageHits!, transcriptDifferential: 2 },
      timings: { ...statsRun.stats!.timings, transcriptDiffSeconds: 3 },
      transcriptDiff,
    },
  });

  it('counts transcript hits in the stage hits column', () => {
    const table = renderTable([withDiff({ status: 'ok', coverage: 0.93, spans: 2 })]);
    expect(table.getByText(cellText('0 fingerprint / 3 text / 11 cross-fetch / 2 transcript / 11 LLM'))).toBeTruthy();
  });

  it.each([
    [{ status: 'ok', coverage: 0.934, spans: 2 }, '2 gaps (93% match)'],
    [{ status: 'ok', coverage: 0.97, spans: 1 }, '1 gap (97% match)'],
    [{ status: 'unreliable', coverage: 0.31, spans: 0 }, 'unreliable (31% match)'],
    [{ status: 'error', coverage: null, spans: 0 }, 'failed'],
    [{ status: 'none', coverage: null, spans: 0 }, '-'],
  ] as const)('renders %o as %s', (diff, text) => {
    const { container } = render(<ProcessingRunsTable runs={[withDiff({ ...diff })]} />);
    const headers = [...container.querySelectorAll('thead th')].map((h) => h.textContent);
    const cells = container.querySelectorAll('tbody tr:first-child td');
    expect(cells[headers.indexOf('Transcript diff')].textContent).toBe(text);
  });

  it('lists the transcript diff timing', () => {
    const table = renderTable([withDiff({ status: 'ok', coverage: 0.9, spans: 0 })]);
    fireEvent.click(table.getByRole('button', { name: /show details for run #2/i }));
    const dts = table.getAllByText('Transcript diff', { selector: 'dt' });
    expect(dts.some((dt) => dt.nextSibling?.textContent === '3s')).toBe(true);
  });
});

describe('ProcessingRunsTable: incomplete run cost', () => {
  it('labels the run total as known spend when a phase has no recorded cost', () => {
    const table = renderTable([retryPhaseRun]);
    expect(table.getAllByText(/Known \$/).length).toBeGreaterThan(0);
    expect(table.getAllByText('Incomplete').length).toBeGreaterThan(0);
  });

  it('shows a plain amount when every phase is priced', () => {
    const table = renderTable([phaseRun]);
    expect(table.queryByText('Incomplete')).toBeNull();
    expect(table.getAllByText('$0.0500').length).toBeGreaterThan(0);
  });
});

describe('ProcessingRunsTable: wide-table layout', () => {
  it('scrolls the desktop table instead of letting a parent clip it', () => {
    const { container } = render(<ProcessingRunsTable runs={[statsRun]} />);
    const table = container.querySelector('table') as HTMLTableElement;
    expect(table.parentElement?.className).toContain('overflow-x-auto');
  });

  it('drops the low-priority columns below lg', () => {
    const table = renderTable([statsRun]);
    for (const label of ['Audio length', 'Stage hits']) {
      expect(table.getByRole('columnheader', { name: label }).className).toContain('hidden lg:table-cell');
    }
    expect(table.getByRole('columnheader', { name: 'Cost' }).className).not.toContain('hidden');
  });

  it('moves Windows, Transcript diff and Second scan into the expanded row below xl', () => {
    const table = renderTable([statsRun]);
    for (const label of ['Windows', 'Transcript diff', 'Second scan']) {
      expect(table.getByRole('columnheader', { name: label }).className).toContain('hidden xl:table-cell');
    }
    fireEvent.click(table.getByRole('button', { name: /show details for run #2/i }));
    const detail = table.getAllByText('Windows', { selector: 'dt' }).find((dt) => dt.closest('dl')?.className.includes('xl:hidden'));
    expect(detail?.nextSibling?.textContent).toBeTruthy();
  });

  it('keeps stage hits and tokens as whole parts so they wrap between parts', () => {
    const table = renderTable([statsRun]);
    const part = table.getAllByText('11 LLM')[0];
    expect(part.className).toContain('whitespace-nowrap');
  });
});

describe('failed run error disclosure', () => {
  const failedRun: EpisodeProcessingRun = {
    runNumber: 4,
    processedAt: '2026-07-18T10:00:00Z',
    status: 'failed',
    adsDetected: 0,
    processingDurationSeconds: 12,
    errorMessage: 'Whisper endpoint returned 503',
    inputTokens: 0,
    outputTokens: 0,
    llmCost: 0,
    stats: null,
  };

  it('keeps the message out of the collapsed row behind a focusable badge', () => {
    render(<ProcessingRunsTable runs={[failedRun]} />);
    const toggles = screen.getAllByRole('button', { name: 'Show error for run #4' });
    expect(toggles[0].getAttribute('aria-expanded')).toBe('false');
    expect(toggles[0].textContent).toBe('Failed');
    expect(screen.queryByText('Whisper endpoint returned 503')).toBeNull();
  });

  it('reveals the error text and a copy action in the expanded row', () => {
    render(<ProcessingRunsTable runs={[failedRun]} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Show error for run #4' })[0]);

    expect(screen.getAllByText('Whisper endpoint returned 503').length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Copy error' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Hide error for run #4' })[0].getAttribute('aria-expanded')).toBe('true');
  });

  it('expands from the row chevron too and keeps its accessible name', () => {
    render(<ProcessingRunsTable runs={[failedRun]} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Show details for run #4' })[0]);
    expect(screen.getAllByText('Whisper endpoint returned 503').length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Hide details for run #4' }).length).toBeGreaterThan(0);
  });

  it('renders a plain label when a failure carries no message', () => {
    render(<ProcessingRunsTable runs={[{ ...failedRun, errorMessage: null }]} />);
    expect(screen.queryByRole('button', { name: /error for run/i })).toBeNull();
    expect(screen.getAllByText('Failed').length).toBeGreaterThan(0);
  });
});

describe('chapter degradation result', () => {
  const degradedRun: EpisodeProcessingRun = {
    ...statsRun,
    stats: {
      ...statsRun.stats!,
      chaptersDegraded: true,
      chaptersDegradedReason: 'Chapter AI is unavailable. Check Settings > AI Models, then try again.',
    },
  };

  it('shows only a compact Warning badge while collapsed', () => {
    render(<ProcessingRunsTable runs={[degradedRun]} />);
    const badges = screen.getAllByRole('button', { name: `Show warning for run #${degradedRun.runNumber}` });
    expect(badges).toHaveLength(2);
    expect(badges[0].textContent).toBe('Warning');
    expect(badges[0].getAttribute('title')).toBe('completed with chapter warning');
    expect(badges[0].getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByText(degradedRun.stats!.chaptersDegradedReason!)).toBeNull();
    expect(screen.queryByText(/regenerate chapters after recovery/i)).toBeNull();
  });

  it('shows the warning and fix text in the desktop row and the mobile card once expanded', () => {
    const { container } = render(<ProcessingRunsTable runs={[degradedRun]} />);
    fireEvent.click(screen.getAllByRole('button', { name: `Show warning for run #${degradedRun.runNumber}` })[0]);
    expect(screen.getAllByText(degradedRun.stats!.chaptersDegradedReason!)).toHaveLength(2);
    expect(screen.getAllByText(/regenerate chapters after recovery/i)).toHaveLength(2);
    expect(screen.getAllByText('Completed with chapter warning')).toHaveLength(2);
    expect(container.querySelectorAll('[aria-expanded="true"]').length).toBeGreaterThan(0);
  });

  it('keeps legacy and failed runs on their existing result labels', () => {
    render(<ProcessingRunsTable runs={[legacyRun, {
      ...legacyRun,
      runNumber: 8,
      status: 'failed',
      errorMessage: 'Audio processing failed',
      stats: { chaptersDegraded: true, chaptersDegradedReason: 'Chapter warning' },
    }]} />);

    expect(screen.getAllByText('Completed')).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: 'Show error for run #8' })).toHaveLength(2);
    expect(screen.queryByRole('button', { name: /warning for run/i })).toBeNull();
  });
});

describe('mobile run cards', () => {
  it('collapse the detail list behind the disclosure and keep a date and version summary', () => {
    const { container } = render(<ProcessingRunsTable runs={[{ ...statsRun, appVersion: '2.103.0' }]} />);
    const cards = within(container.querySelector('.lg\\:hidden') as HTMLElement);
    expect(cards.getByText(/v2\.103\.0/)).toBeTruthy();
    expect(cards.queryByText('Run time')).toBeNull();
    fireEvent.click(cards.getByRole('button', { name: /show details for run #2/i }));
    expect(cards.getByText('Run time')).toBeTruthy();
  });
});
