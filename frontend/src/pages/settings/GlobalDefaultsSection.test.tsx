/**
 * Global defaults section: feed refresh interval and the Podping notifications toggle. Segment actions
 * are in SegmentActionsSection.test.tsx.
 */
import { useState, type ComponentProps } from 'react';
import { beforeEach, describe, it, expect, vi, afterEach } from 'vitest';
import { render as rtlRender, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { expectNotGatedByLlm } from '../../test/llmGate';
import GlobalDefaultsSection from './GlobalDefaultsSection';
import type { EpisodeLogLevel, LowAdYieldAction } from '../../api/types';
import { llmState } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

const { mockGetPodpingNodes } = vi.hoisted(() => ({
  mockGetPodpingNodes: vi.fn(),
}));

vi.mock('../../api/podping', () => ({
  podpingNodesQueryKey: ['podping', 'nodes'],
  getPodpingNodes: (...args: unknown[]) => mockGetPodpingNodes(...args),
  updatePodpingNodes: async (nodes: string[]) => ({ nodes, defaults: nodes }),
  resetPodpingNodes: async () => ({
    nodes: ['https://one.example'], defaults: ['https://one.example'],
  }),
}));

function render(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  );
}

function Harness({ onCommit, overrides }: {
  onCommit: (minutes: number) => void;
  overrides?: Partial<ComponentProps<typeof GlobalDefaultsSection>>;
}) {
  const [minutes, setMinutes] = useState(15);
  return (
    <>
      <GlobalDefaultsSection
        reprocessCorrectionsPolicy="keep"
        onReprocessCorrectionsPolicyChange={vi.fn()}
        autoProcessEnabled={false}
        onAutoProcessEnabledChange={() => {}}
        autoProcessMaxAgeHours={48}
        onAutoProcessMaxAgeHoursChange={() => {}}
        feedAddBackfillCount={0}
        onFeedAddBackfillCountChange={vi.fn()}
        dormantFeedDays={0}
        onDormantFeedDaysChange={() => {}}
        rssRefreshIntervalMinutes={minutes}
        onRssRefreshIntervalMinutesChange={setMinutes}
        adaptiveRefreshEnabled={true}
        onAdaptiveRefreshEnabledChange={() => {}}
        adaptiveRefreshMaxMinutes={60}
        onAdaptiveRefreshMaxMinutesChange={() => {}}
        podpingEnabled={false}
        onPodpingEnabledChange={() => {}}
        maxFeedEpisodes={10}
        onMaxFeedEpisodesChange={() => {}}
        onlyExposeProcessedDefault={false}
        onOnlyExposeProcessedDefaultChange={() => {}}
        feedItunesBlock={true}
        onFeedItunesBlockChange={() => {}}
        requireManualApprovalDefault={false}
        onRequireManualApprovalDefaultChange={() => {}}
        preciseCutEdges={false}
        onPreciseCutEdgesChange={() => {}}
        cutEdgePauseDropDb={15}
        onCutEdgePauseDropDbChange={() => {}}
        cutEdgeCrossfadeMs={40}
        onCutEdgeCrossfadeMsChange={() => {}}
        heldWidenSeconds={0}
        onHeldWidenSecondsChange={() => {}}
        lowAdYieldAction="nothing"
        onLowAdYieldActionChange={() => {}}
        episodeLogRetentionDays={30}
        onEpisodeLogRetentionDaysChange={() => {}}
        episodeLogLevel="debug"
        onEpisodeLogLevelChange={() => {}}
        textRecurrenceHints={false}
        onTextRecurrenceHintsChange={() => {}}
        differentialFetchMode="auto"
        onDifferentialFetchModeChange={() => {}}
        {...overrides}
      />
      <button onClick={() => onCommit(minutes)}>Commit</button>
    </>
  );
}

interface PodpingState {
  podpingEnabled: boolean;
}

function PodpingHarness({ onCommit }: { onCommit: (payload: PodpingState) => void }) {
  const [podpingEnabled, setPodpingEnabled] = useState(false);
  return (
    <>
      <GlobalDefaultsSection
        reprocessCorrectionsPolicy="keep"
        onReprocessCorrectionsPolicyChange={vi.fn()}
        autoProcessEnabled={false}
        onAutoProcessEnabledChange={() => {}}
        autoProcessMaxAgeHours={48}
        onAutoProcessMaxAgeHoursChange={() => {}}
        feedAddBackfillCount={0}
        onFeedAddBackfillCountChange={vi.fn()}
        dormantFeedDays={0}
        onDormantFeedDaysChange={() => {}}
        rssRefreshIntervalMinutes={15}
        onRssRefreshIntervalMinutesChange={() => {}}
        adaptiveRefreshEnabled={true}
        onAdaptiveRefreshEnabledChange={() => {}}
        adaptiveRefreshMaxMinutes={60}
        onAdaptiveRefreshMaxMinutesChange={() => {}}
        podpingEnabled={podpingEnabled}
        onPodpingEnabledChange={setPodpingEnabled}
        maxFeedEpisodes={10}
        onMaxFeedEpisodesChange={() => {}}
        onlyExposeProcessedDefault={false}
        onOnlyExposeProcessedDefaultChange={() => {}}
        feedItunesBlock={true}
        onFeedItunesBlockChange={() => {}}
        requireManualApprovalDefault={false}
        onRequireManualApprovalDefaultChange={() => {}}
        preciseCutEdges={false}
        onPreciseCutEdgesChange={() => {}}
        cutEdgePauseDropDb={15}
        onCutEdgePauseDropDbChange={() => {}}
        cutEdgeCrossfadeMs={40}
        onCutEdgeCrossfadeMsChange={() => {}}
        heldWidenSeconds={0}
        onHeldWidenSecondsChange={() => {}}
        lowAdYieldAction="nothing"
        onLowAdYieldActionChange={() => {}}
        episodeLogRetentionDays={30}
        onEpisodeLogRetentionDaysChange={() => {}}
        episodeLogLevel="debug"
        onEpisodeLogLevelChange={() => {}}
        textRecurrenceHints={false}
        onTextRecurrenceHintsChange={() => {}}
        differentialFetchMode="auto"
        onDifferentialFetchModeChange={() => {}}
      />
      <button onClick={() => onCommit({ podpingEnabled })}>Commit</button>
    </>
  );
}

beforeEach(() => {
  localStorage.setItem('settings-section-global-defaults', 'true');
  localStorage.removeItem('settings-section-podping-servers');
  mockGetPodpingNodes.mockReset();
  mockGetPodpingNodes.mockResolvedValue({
    nodes: ['https://one.example'], defaults: ['https://one.example'],
  });
});

describe('GlobalDefaultsSection: Podping notifications toggle', () => {
  it('renders off by default', () => {
    render(<PodpingHarness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Podping notifications' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(screen.queryByLabelText('Hive RPC node 1')).toBeNull();
    expect(mockGetPodpingNodes).not.toHaveBeenCalled();
  });

  it('commits { podpingEnabled: true } after switching on', async () => {
    let committed: PodpingState | null = null;
    render(<PodpingHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    await user.click(screen.getByRole('switch', { name: 'Podping notifications' }));
    await user.click(screen.getByRole('button', { name: 'Commit' }));

    expect(committed).toEqual({ podpingEnabled: true });
  });

  it('commits { podpingEnabled: false } after switching on then off again', async () => {
    let committed: PodpingState | null = null;
    render(<PodpingHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const toggle = screen.getByRole('switch', { name: 'Podping notifications' });
    await user.click(toggle);
    await user.click(toggle);
    await user.click(screen.getByRole('button', { name: 'Commit' }));

    expect(committed).toEqual({ podpingEnabled: false });
  });

  it('shows the nested server editor only while enabled and preserves its draft', async () => {
    const user = userEvent.setup();
    render(<PodpingHarness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Podping notifications' });

    await user.click(toggle);
    const input = await screen.findByLabelText('Hive RPC node 1');
    expect(mockGetPodpingNodes).toHaveBeenCalledOnce();
    await user.clear(input);
    await user.type(input, 'https://draft.example');

    await user.click(toggle);
    expect(screen.queryByLabelText('Hive RPC node 1')).toBeNull();
    await user.click(toggle);

    expect(await screen.findByDisplayValue('https://draft.example')).toBeDefined();
    await waitFor(() => expect(mockGetPodpingNodes).toHaveBeenCalledOnce());
  });
});

describe('GlobalDefaultsSection: feed add backfill', () => {
  it('renders the field with its bounds and help text and commits a typed value', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onFeedAddBackfillCountChange: onChange }} />);
    const input = screen.getByLabelText('Episodes to process when a feed is added') as HTMLInputElement;
    expect(input.value).toBe('0');
    expect(input.min).toBe('0');
    expect(input.max).toBe('25');
    expect(screen.getByText(/processed regardless of age\. 0 turns it off\./)).toBeDefined();
    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, '5');
    expect(onChange).toHaveBeenLastCalledWith(5);
  });
});

describe('GlobalDefaultsSection: auto-process window', () => {
  it('renders the field with its help text and commits a typed value', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onAutoProcessMaxAgeHoursChange: onChange }} />);
    const input = screen.getByLabelText('Auto-process episodes published within') as HTMLInputElement;
    expect(input.value).toBe('48');
    expect(input.min).toBe('1');
    expect(input.max).toBe('720');
    expect(screen.getByText(/Set it longer than the gap between runs/)).toBeDefined();

    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, '168');
    expect(onChange).toHaveBeenLastCalledWith(168);
  });

  it('rounds a fractional entry to a whole number of hours', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onAutoProcessMaxAgeHoursChange: onChange }} />);
    const input = screen.getByLabelText('Auto-process episodes published within');
    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, '48.5');
    expect(onChange).toHaveBeenLastCalledWith(49);
  });
});

describe('GlobalDefaultsSection: dormant feed days', () => {
  it('renders 0 (off) with its help text and commits a typed value', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onDormantFeedDaysChange: onChange }} />);
    const input = screen.getByLabelText('Pause auto-process for unrequested feeds') as HTMLInputElement;
    expect(input.value).toBe('0');
    expect(input.min).toBe('0');
    expect(input.max).toBe('3650');
    expect(screen.getByText(/pauses auto-processing until its next fetch/)).toBeDefined();

    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, '30');
    expect(onChange).toHaveBeenLastCalledWith(30);
  });
});

describe('GlobalDefaultsSection: no Segment actions details block', () => {
  it('does not render a Segment actions details element (moved to SegmentActionsSection)', () => {
    const { container } = render(<Harness onCommit={() => {}} />);
    expect(screen.queryByText('Segment actions')).toBeNull();
    expect(container.querySelector('details')).toBeNull();
  });
});

interface LowAdYieldState {
  lowAdYieldAction: LowAdYieldAction;
}

function LowAdYieldHarness({ onCommit }: { onCommit: (payload: LowAdYieldState) => void }) {
  const [lowAdYieldAction, setLowAdYieldAction] = useState<LowAdYieldAction>('nothing');
  return (
    <>
      <GlobalDefaultsSection
        reprocessCorrectionsPolicy="keep"
        onReprocessCorrectionsPolicyChange={vi.fn()}
        autoProcessEnabled={false}
        onAutoProcessEnabledChange={() => {}}
        autoProcessMaxAgeHours={48}
        onAutoProcessMaxAgeHoursChange={() => {}}
        feedAddBackfillCount={0}
        onFeedAddBackfillCountChange={vi.fn()}
        dormantFeedDays={0}
        onDormantFeedDaysChange={() => {}}
        rssRefreshIntervalMinutes={15}
        onRssRefreshIntervalMinutesChange={() => {}}
        adaptiveRefreshEnabled={true}
        onAdaptiveRefreshEnabledChange={() => {}}
        adaptiveRefreshMaxMinutes={60}
        onAdaptiveRefreshMaxMinutesChange={() => {}}
        podpingEnabled={false}
        onPodpingEnabledChange={() => {}}
        maxFeedEpisodes={10}
        onMaxFeedEpisodesChange={() => {}}
        onlyExposeProcessedDefault={false}
        onOnlyExposeProcessedDefaultChange={() => {}}
        feedItunesBlock={true}
        onFeedItunesBlockChange={() => {}}
        requireManualApprovalDefault={false}
        onRequireManualApprovalDefaultChange={() => {}}
        preciseCutEdges={false}
        onPreciseCutEdgesChange={() => {}}
        cutEdgePauseDropDb={15}
        onCutEdgePauseDropDbChange={() => {}}
        cutEdgeCrossfadeMs={40}
        onCutEdgeCrossfadeMsChange={() => {}}
        heldWidenSeconds={0}
        onHeldWidenSecondsChange={() => {}}
        lowAdYieldAction={lowAdYieldAction}
        onLowAdYieldActionChange={setLowAdYieldAction}
        episodeLogRetentionDays={30}
        onEpisodeLogRetentionDaysChange={() => {}}
        episodeLogLevel="debug"
        onEpisodeLogLevelChange={() => {}}
        textRecurrenceHints={false}
        onTextRecurrenceHintsChange={() => {}}
        differentialFetchMode="auto"
        onDifferentialFetchModeChange={() => {}}
      />
      <button onClick={() => onCommit({ lowAdYieldAction })}>Commit</button>
    </>
  );
}

describe('GlobalDefaultsSection: low ad yield action', () => {
  it('defaults to Do nothing', () => {
    render(<LowAdYieldHarness onCommit={() => {}} />);
    const select = screen.getByLabelText('When an episode detects fewer ads than usual') as HTMLSelectElement;
    expect(select.value).toBe('nothing');
  });

  it('offers all four actions', () => {
    render(<LowAdYieldHarness onCommit={() => {}} />);
    const select = screen.getByLabelText('When an episode detects fewer ads than usual') as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(
      ['nothing', 'redetect', 'reprocess', 'full']);
  });

  it('commits the chosen action', async () => {
    let committed: LowAdYieldState | null = null;
    render(<LowAdYieldHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    await user.selectOptions(
      screen.getByLabelText('When an episode detects fewer ads than usual'), 'full');
    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.lowAdYieldAction).toBe('full');
  });
});

interface EpisodeLogState {
  retentionDays: number;
  level: EpisodeLogLevel;
}

function EpisodeLogHarness({ onCommit }: { onCommit: (payload: EpisodeLogState) => void }) {
  const [retentionDays, setRetentionDays] = useState(30);
  const [level, setLevel] = useState<EpisodeLogLevel>('debug');
  return (
    <>
      <GlobalDefaultsSection
        reprocessCorrectionsPolicy="keep"
        onReprocessCorrectionsPolicyChange={vi.fn()}
        autoProcessEnabled={false}
        onAutoProcessEnabledChange={() => {}}
        autoProcessMaxAgeHours={48}
        onAutoProcessMaxAgeHoursChange={() => {}}
        feedAddBackfillCount={0}
        onFeedAddBackfillCountChange={vi.fn()}
        dormantFeedDays={0}
        onDormantFeedDaysChange={() => {}}
        rssRefreshIntervalMinutes={15}
        onRssRefreshIntervalMinutesChange={() => {}}
        adaptiveRefreshEnabled={true}
        onAdaptiveRefreshEnabledChange={() => {}}
        adaptiveRefreshMaxMinutes={60}
        onAdaptiveRefreshMaxMinutesChange={() => {}}
        podpingEnabled={false}
        onPodpingEnabledChange={() => {}}
        maxFeedEpisodes={10}
        onMaxFeedEpisodesChange={() => {}}
        onlyExposeProcessedDefault={false}
        onOnlyExposeProcessedDefaultChange={() => {}}
        feedItunesBlock={true}
        onFeedItunesBlockChange={() => {}}
        requireManualApprovalDefault={false}
        onRequireManualApprovalDefaultChange={() => {}}
        preciseCutEdges={false}
        onPreciseCutEdgesChange={() => {}}
        cutEdgePauseDropDb={15}
        onCutEdgePauseDropDbChange={() => {}}
        cutEdgeCrossfadeMs={40}
        onCutEdgeCrossfadeMsChange={() => {}}
        heldWidenSeconds={0}
        onHeldWidenSecondsChange={() => {}}
        lowAdYieldAction="nothing"
        onLowAdYieldActionChange={() => {}}
        episodeLogRetentionDays={retentionDays}
        onEpisodeLogRetentionDaysChange={setRetentionDays}
        episodeLogLevel={level}
        onEpisodeLogLevelChange={setLevel}
        textRecurrenceHints={false}
        onTextRecurrenceHintsChange={() => {}}
        differentialFetchMode="auto"
        onDifferentialFetchModeChange={() => {}}
      />
      <button onClick={() => onCommit({ retentionDays, level })}>Commit</button>
    </>
  );
}

describe('GlobalDefaultsSection: episode run logs', () => {
  it('shows the current retention and level', () => {
    render(<EpisodeLogHarness onCommit={() => {}} />);
    expect((screen.getByLabelText('Keep episode run logs for') as HTMLInputElement).value).toBe('30');
    expect((screen.getByLabelText('Detail kept in a run log') as HTMLSelectElement).value).toBe('debug');
  });

  it('commits a new retention value', async () => {
    let committed: EpisodeLogState | null = null;
    render(<EpisodeLogHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const input = screen.getByLabelText('Keep episode run logs for');
    await user.clear(input);
    await user.type(input, '7');
    await user.tab();
    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.retentionDays).toBe(7);
  });

  it('commits the chosen level', async () => {
    let committed: EpisodeLogState | null = null;
    render(<EpisodeLogHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    await user.selectOptions(screen.getByLabelText('Detail kept in a run log'), 'info');
    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.level).toBe('info');
  });
});

interface TextRecurrenceHintsState {
  textRecurrenceHints: boolean;
}

function TextRecurrenceHintsHarness({ onCommit }: { onCommit: (payload: TextRecurrenceHintsState) => void }) {
  const [textRecurrenceHints, setTextRecurrenceHints] = useState(false);
  return (
    <>
      <GlobalDefaultsSection
        reprocessCorrectionsPolicy="keep"
        onReprocessCorrectionsPolicyChange={vi.fn()}
        autoProcessEnabled={false}
        onAutoProcessEnabledChange={() => {}}
        autoProcessMaxAgeHours={48}
        onAutoProcessMaxAgeHoursChange={() => {}}
        feedAddBackfillCount={0}
        onFeedAddBackfillCountChange={vi.fn()}
        dormantFeedDays={0}
        onDormantFeedDaysChange={() => {}}
        rssRefreshIntervalMinutes={15}
        onRssRefreshIntervalMinutesChange={() => {}}
        adaptiveRefreshEnabled={true}
        onAdaptiveRefreshEnabledChange={() => {}}
        adaptiveRefreshMaxMinutes={60}
        onAdaptiveRefreshMaxMinutesChange={() => {}}
        podpingEnabled={false}
        onPodpingEnabledChange={() => {}}
        maxFeedEpisodes={10}
        onMaxFeedEpisodesChange={() => {}}
        onlyExposeProcessedDefault={false}
        onOnlyExposeProcessedDefaultChange={() => {}}
        feedItunesBlock={true}
        onFeedItunesBlockChange={() => {}}
        requireManualApprovalDefault={false}
        onRequireManualApprovalDefaultChange={() => {}}
        preciseCutEdges={false}
        onPreciseCutEdgesChange={() => {}}
        cutEdgePauseDropDb={15}
        onCutEdgePauseDropDbChange={() => {}}
        cutEdgeCrossfadeMs={40}
        onCutEdgeCrossfadeMsChange={() => {}}
        heldWidenSeconds={0}
        onHeldWidenSecondsChange={() => {}}
        lowAdYieldAction="nothing"
        onLowAdYieldActionChange={() => {}}
        episodeLogRetentionDays={30}
        onEpisodeLogRetentionDaysChange={() => {}}
        episodeLogLevel="debug"
        onEpisodeLogLevelChange={() => {}}
        textRecurrenceHints={textRecurrenceHints}
        onTextRecurrenceHintsChange={setTextRecurrenceHints}
        differentialFetchMode="auto"
        onDifferentialFetchModeChange={() => {}}
      />
      <button onClick={() => onCommit({ textRecurrenceHints })}>Commit</button>
    </>
  );
}

describe('GlobalDefaultsSection: Text recurrence hints toggle', () => {
  it('renders off by default', () => {
    render(<TextRecurrenceHintsHarness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Text recurrence hints' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
  });

  it('commits { textRecurrenceHints: true } after switching on', async () => {
    let committed: TextRecurrenceHintsState | null = null;
    render(<TextRecurrenceHintsHarness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    await user.click(screen.getByRole('switch', { name: 'Text recurrence hints' }));
    await user.click(screen.getByRole('button', { name: 'Commit' }));

    expect(committed).toEqual({ textRecurrenceHints: true });
  });
});

describe('GlobalDefaultsSection: Require manual approval toggle', () => {
  it('reflects the prop and reports changes', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ requireManualApprovalDefault: false, onRequireManualApprovalDefaultChange: onChange }} />);
    const toggle = screen.getByRole('switch', { name: 'Require manual approval' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    await userEvent.setup().click(toggle);
    expect(onChange).toHaveBeenCalledWith(true);
    expect(screen.getByText(/Episode review tab/)).toBeTruthy();
  });
});

describe('GlobalDefaultsSection: Precise cut edges toggle', () => {
  it('is off by default and reports the change when toggled', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ preciseCutEdges: false, onPreciseCutEdgesChange: onChange }} />);
    const toggle = screen.getByRole('switch', { name: 'Precise cut edges' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    await userEvent.setup().click(toggle);
    expect(onChange).toHaveBeenCalledWith(true);
    expect(screen.getByText(/nearest pause/)).toBeTruthy();
  });

  it('reflects the prop value when on', () => {
    render(<Harness onCommit={() => {}} overrides={{ preciseCutEdges: true }} />);
    const toggle = screen.getByRole('switch', { name: 'Precise cut edges' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
  });

  it('renders pause drop and crossfade inputs and commits changes', async () => {
    const onDropChange = vi.fn();
    const onFadeChange = vi.fn();
    render(
      <Harness
        onCommit={() => {}}
        overrides={{
          preciseCutEdges: true,
          onCutEdgePauseDropDbChange: onDropChange,
          onCutEdgeCrossfadeMsChange: onFadeChange,
        }}
      />,
    );
    const dropInput = screen.getByLabelText('Pause drop below speech (dB)') as HTMLInputElement;
    const fadeInput = screen.getByLabelText('Cut edge crossfade (ms)') as HTMLInputElement;
    expect(dropInput.value).toBe('15');
    expect(dropInput.min).toBe('6');
    expect(dropInput.max).toBe('40');
    expect(fadeInput.value).toBe('40');
    expect(fadeInput.min).toBe('0');
    expect(fadeInput.max).toBe('200');
    const user = userEvent.setup();
    await user.clear(dropInput);
    await user.type(dropInput, '12.5');
    expect(onDropChange).toHaveBeenLastCalledWith(12.5);
    await user.clear(fadeInput);
    await user.type(fadeInput, '80');
    expect(onFadeChange).toHaveBeenLastCalledWith(80);
  });
});

describe('GlobalDefaultsSection: Precise cut edges inputs visibility', () => {
  it('hides pause drop and crossfade inputs while the toggle is off', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.queryByLabelText('Pause drop below speech (dB)')).toBeNull();
    expect(screen.queryByLabelText('Cut edge crossfade (ms)')).toBeNull();
  });
});

describe('GlobalDefaultsSection: Widen held ads', () => {
  it('sits right after Require manual approval with both effects in the help text', () => {
    render(<Harness onCommit={() => {}} />);
    const input = screen.getByLabelText('Widen held ads by (seconds)') as HTMLInputElement;
    expect(input.value).toBe('0');
    expect(input.min).toBe('0');
    expect(input.max).toBe('120');
    const approval = screen.getByRole('switch', { name: 'Require manual approval' });
    expect(approval.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText(/Above 0, Adjust approves the ad at once\./)).toBeDefined();
  });

  it('commits a typed value', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onHeldWidenSecondsChange: onChange }} />);
    const user = userEvent.setup();
    const input = screen.getByLabelText('Widen held ads by (seconds)');
    await user.clear(input);
    await user.type(input, '60');
    expect(onChange).toHaveBeenLastCalledWith(60);
  });
});

describe('GlobalDefaultsSection: Mark served feeds private toggle', () => {
  it('reflects the prop and reports changes', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ feedItunesBlock: true, onFeedItunesBlockChange: onChange }} />);
    const toggle = screen.getByRole('switch', { name: 'Mark served feeds private' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    await userEvent.setup().click(toggle);
    expect(onChange).toHaveBeenCalledWith(false);
    expect(screen.getByText(/must be re-added/)).toBeTruthy();
  });
});

describe('GlobalDefaultsSection: LLM provider None', () => {
  it('leaves the verification pass control to the Transcription section', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.queryByLabelText('Verification pass by default')).toBeNull();
    expectNotGatedByLlm(screen.getByLabelText('Cross-fetch differential default'));
  });
});

describe('GlobalDefaultsSection: adaptive refresh', () => {
  it('reports the toggle and shows the longest wait only while it is on', async () => {
    const onChange = vi.fn();
    const { rerender } = render(<Harness onCommit={() => {}} overrides={{ adaptiveRefreshEnabled: true, onAdaptiveRefreshEnabledChange: onChange }} />);
    const toggle = screen.getByRole('switch', { name: 'Adapt refresh to each feed' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect((screen.getByLabelText('Longest wait for a healthy feed') as HTMLInputElement).value).toBe('60');
    await userEvent.setup().click(toggle);
    expect(onChange).toHaveBeenCalledWith(false);
    rerender(<QueryClientProvider client={new QueryClient()}><Harness onCommit={() => {}} overrides={{ adaptiveRefreshEnabled: false }} /></QueryClientProvider>);
    expect(screen.queryByLabelText('Longest wait for a healthy feed')).toBeNull();
  });

  it('commits a new longest wait', async () => {
    const onChange = vi.fn();
    render(<Harness onCommit={() => {}} overrides={{ onAdaptiveRefreshMaxMinutesChange: onChange }} />);
    const input = screen.getByLabelText('Longest wait for a healthy feed');
    const user = userEvent.setup();
    await user.clear(input);
    await user.type(input, '120');
    expect(onChange).toHaveBeenLastCalledWith(120);
  });
});
describe('GlobalDefaultsSection: episode corrections on reprocess', () => {
  it('renders keep/delete/auto options and reports changes', async () => {
    const onChange = vi.fn();
    render(
      <Harness
        onCommit={() => {}}
        overrides={{
          reprocessCorrectionsPolicy: 'keep',
          onReprocessCorrectionsPolicyChange: onChange,
        }}
      />,
    );
    const select = screen.getByLabelText('Episode corrections on reprocess') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => [o.value, o.textContent])).toEqual([
      ['keep', 'Keep corrections'],
      ['delete', 'Discard corrections'],
      ['auto', 'Discard if original is kept'],
    ]);
    expect(select.value).toBe('keep');
    await userEvent.setup().selectOptions(select, 'delete');
    expect(onChange).toHaveBeenCalledWith('delete');
    await userEvent.setup().selectOptions(select, 'auto');
    expect(onChange).toHaveBeenCalledWith('auto');
  });
});
