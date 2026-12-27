import { render, screen, waitFor } from '@testing-library/react';
import { cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AdReviewModal, { type AdReviewItem } from './AdReviewModal';

const mockReprocess = vi.fn();
const mockGetFeed = vi.fn();
const mockGetSettings = vi.fn();

vi.mock('wavesurfer.js', () => ({
  default: { create: vi.fn(() => ({ on: vi.fn(), destroy: vi.fn() })) },
}));
vi.mock('wavesurfer.js/dist/plugins/regions.esm.js', () => ({
  default: {
    create: vi.fn(() => ({
      addRegion: vi.fn(() => ({ setOptions: vi.fn() })),
    })),
  },
}));
const peaksState = vi.hoisted(() => ({
  value: { peaks: [0.2, 0.5, 0.3] as number[] | null, peakResolutionMs: 100, peaksError: null as string | null },
  retry: vi.fn(),
}));
vi.mock('./ad-editor/usePeaks', () => ({
  usePeaks: () => {
    return { ...peaksState.value, loading: !peaksState.value.peaks && !peaksState.value.peaksError, retry: peaksState.retry };
  },
}));
vi.mock('../api/sponsors', () => ({
  getSponsors: vi.fn().mockResolvedValue([]),
}));
vi.mock('../api/feeds', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/feeds')>()),
  reprocessEpisode: (...a: unknown[]) => mockReprocess(...a),
  getFeed: (...a: unknown[]) => mockGetFeed(...a),
}));
vi.mock('../api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/settings')>()),
  getSettings: (...a: unknown[]) => mockGetSettings(...a),
}));
type MockRun = { start: number; end: number; text: string };

// Real transcript selection is covered by TextSelectionPanel.test.tsx; here
// the double just needs to call onRunsChange with whatever the test wants,
// so these tests stay focused on AdReviewModal's own submit/label logic.
vi.mock('./ad-editor/TextSelectionPanel', () => ({
  runKey: (run: MockRun) => JSON.stringify([run.start, run.end, run.text]),
  default: ({ onRunsChange, onSelectionChange, disabled = false }: {
    onRunsChange: (runs: MockRun[]) => void;
    onSelectionChange: (start: number, end: number, text: string) => void;
    disabled?: boolean;
  }) => {
    const updateRuns = (runs: MockRun[]) => {
      onRunsChange(runs);
      const current = runs[runs.length - 1];
      if (current) onSelectionChange(current.start, current.end, current.text);
    };
    return (
    <div data-testid="text-selection-panel">
      <button
        type="button"
        disabled={disabled}
        onClick={() => updateRuns([
          { start: 30, end: 40, text: 'a'.repeat(60) },
          { start: 10, end: 20, text: 'b'.repeat(60) },
        ])}
      >
        set two valid runs
      </button>
      <button
        type="button"
        disabled={disabled}
        onClick={() => updateRuns([
          { start: 10, end: 20, text: 'a'.repeat(60) },
          { start: 30, end: 40, text: 'short' },
        ])}
      >
        set two runs one short
      </button>
      <button
        type="button"
        disabled={disabled}
        onClick={() => updateRuns([
          { start: 10, end: 20, text: 'b'.repeat(60) },
          { start: 30, end: 40, text: 'c'.repeat(60) },
        ])}
      >
        change second run
      </button>
      <button
        type="button"
        disabled={disabled}
        onClick={() => updateRuns([{ start: 10, end: 20, text: 'b'.repeat(60) }])}
      >
        keep only saved run
      </button>
      <button type="button" aria-label="Remove span 0:10.0 to 0:20.0" disabled={disabled} />
    </div>
    );
  },
}));

vi.mock('./SplitMarkerModal', () => ({
  default: ({ target, onClose, onSplit }: {
    target: { start: number; end: number };
    onClose: () => void;
    onSplit: (r: { markerCount: number; patternIds: number[] }) => void;
  }) => (
    <div data-testid="split-modal" data-start={target.start} data-end={target.end}>
      <button onClick={() => onSplit({ markerCount: 2, patternIds: [1, 2] })}>
        finish split
      </button>
      <button onClick={onClose}>close split</button>
    </div>
  ),
}));

const ITEM: AdReviewItem = {
  podcastSlug: 'example-podcast',
  episodeId: 'a1b2c3d4e5f6',
  start: 100,
  end: 190,
  sponsor: 'Acme',
  reason: 'sponsor read',
  confidence: 0.9,
  detectionStage: 'first_pass',
  patternId: null,
  correctedBounds: null,
};

function renderModal(over: Partial<React.ComponentProps<typeof AdReviewModal>> = {}) {
  const onClose = vi.fn();
  const onSubmit = vi.fn();
  const onSkip = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <AdReviewModal
        item={ITEM}
        episodeDuration={3600}
        onClose={onClose}
        onSubmit={onSubmit}
        onSkip={onSkip}
        {...over}
      />
    </QueryClientProvider>,
  );
  return { onClose, onSubmit, onSkip, ...view };
}

beforeEach(() => {
  vi.clearAllMocks();
  peaksState.value = { peaks: [0.2, 0.5, 0.3], peakResolutionMs: 100, peaksError: null };
  peaksState.retry.mockClear();
  mockReprocess.mockResolvedValue({});
  // No feed override and no global setting: every category resolves to remove.
  mockGetFeed.mockResolvedValue({ segmentCategoryActions: null });
  mockGetSettings.mockResolvedValue({ segmentCategoryActions: { value: {} } });
});

describe('AdReviewModal category hint', () => {
  it('mentions mark alongside cut, beeped, and kept', () => {
    renderModal();
    expect(screen.getByText('Decides whether this span is cut, beeped, kept, or marked as a chapter.')).toBeDefined();
  });
});

describe('AdReviewModal split entry', () => {
  it('opens the split editor on the detected bounds', async () => {
    renderModal();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Split' }));
    const split = screen.getByTestId('split-modal');
    expect(split.getAttribute('data-start')).toBe('100');
    expect(split.getAttribute('data-end')).toBe('190');
  });

  it('hands a finished split to the host when it has a handler', async () => {
    const onSplitSaved = vi.fn();
    const { onClose } = renderModal({ onSplitSaved });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Split' }));
    await user.click(screen.getByRole('button', { name: 'finish split' }));
    expect(onSplitSaved).toHaveBeenCalledWith({ markerCount: 2, patternIds: [1, 2] });
    expect(screen.queryByTestId('split-modal')).toBeNull();
    expect(mockReprocess).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('recuts and closes itself when the host has no split handler', async () => {
    const { onClose } = renderModal();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Split' }));
    await user.click(screen.getByRole('button', { name: 'finish split' }));
    expect(mockReprocess).toHaveBeenCalledWith(
      'example-podcast', 'a1b2c3d4e5f6', 'recut');
    expect(onClose).toHaveBeenCalled();
  });
});

describe('AdReviewModal hideConfirm', () => {
  it('disables Confirm and mutes the C shortcut when confirm has nothing to do', async () => {
    const { onSubmit } = renderModal({ hideConfirm: true });
    const user = userEvent.setup();
    const save = screen.getByRole('button', { name: /Confirm/ });
    expect(save.hasAttribute('disabled')).toBe(true);
    expect(screen.getByText(
      'This ad is already cut. Move a boundary to save an adjustment.')).toBeTruthy();
    await user.keyboard('c');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('C confirms as-detected when confirm is available', async () => {
    const { onSubmit } = renderModal();
    const user = userEvent.setup();
    await user.keyboard('c');
    expect(onSubmit).toHaveBeenCalledWith({ kind: 'confirm', sponsor: 'Acme' });
  });
});

describe('AdReviewModal multi-span submission', () => {
  it('keeps a saved run saved when only the failed run changes before retry', async () => {
    const onCreate = vi.fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('save failed'))
      .mockResolvedValueOnce(undefined);
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(screen.getByText(/Could not save/)).toBeTruthy());
    expect(onCreate.mock.calls.map(([run]) => run.start)).toEqual([10, 30]);

    await user.click(screen.getByRole('button', { name: 'change second run' }));
    expect(screen.getByText(/Saved/)).toBeTruthy();
    expect(screen.getByText(/Not submitted/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(3));
    expect(onCreate.mock.calls.map(([run]) => run.start)).toEqual([10, 30, 30]);
  });

  it('shows the server reason when a span is refused', async () => {
    const reason = 'Self-promo is set to Keep for this feed, so it would stay in. '
      + 'Change category or change it in Feed settings > Segment actions.';
    const onCreate = vi.fn().mockRejectedValue(new Error(reason));
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(reason));
  });

  it('clears the refusal message when the selection is edited', async () => {
    const onCreate = vi.fn().mockRejectedValue(new Error('Refused by the server.'));
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Refused by the server.'));

    await user.click(screen.getByRole('button', { name: 'keep only saved run' }));
    expect(screen.queryByText('Refused by the server.')).toBeNull();
  });

  it('does not resubmit a saved run after failed spans are removed', async () => {
    const onCreate = vi.fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('save failed'));
    const onCreateDone = vi.fn();
    renderModal({ mode: 'create', onCreate, onCreateDone });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));
    await waitFor(() => expect(screen.getByText(/Could not save/)).toBeTruthy());

    await user.click(screen.getByRole('button', { name: 'keep only saved run' }));
    await user.click(screen.getByRole('button', { name: 'By audio' }));
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'Close' }));

    expect(onCreate).toHaveBeenCalledTimes(2);
    expect(onCreateDone).toHaveBeenCalledTimes(1);
  });

  it('uses selected transcript text instead of showing an ignored template editor', async () => {
    renderModal({ mode: 'create', onCreate: vi.fn() });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));

    expect(screen.queryByLabelText(/Text template/)).toBeNull();
    expect(screen.getByText('Each span uses the transcript text you selected.')).toBeTruthy();
  });

  it('disables span editing while a multi-span submission is pending', async () => {
    let resolveCreate: (() => void) | undefined;
    const onCreate = vi.fn()
      .mockImplementationOnce(() => new Promise<void>((resolve) => { resolveCreate = resolve; }))
      .mockResolvedValueOnce(undefined);
    const { onClose, onSkip } = renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: 'change second run' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: 'By audio' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: 'By text' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: 'Remove span 0:10.0 to 0:20.0' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByLabelText('Selection start time').hasAttribute('disabled')).toBe(true);
    expect(screen.getByLabelText('Selection end time').hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: 'Cancel' }).hasAttribute('disabled')).toBe(true);
    await user.keyboard('{Escape}');
    await user.keyboard('s');
    expect(onClose).not.toHaveBeenCalled();
    expect(onSkip).not.toHaveBeenCalled();
    resolveCreate?.();
    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(2));
  });

  it('disables the boundary inputs once a run is saved, even after submission ends', async () => {
    const onCreate = vi.fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('save failed'));
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'By text' }));
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.type(screen.getByLabelText(/Sponsor name/), 'Acme');
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(screen.getByText(/Could not save/)).toBeTruthy());

    // The saved run's template is locked (hasSavedRun); the boundary inputs
    // must follow or nudging them flips Done back to Save and re-submits.
    expect(screen.getByLabelText('Selection start time').hasAttribute('disabled')).toBe(true);
    expect(screen.getByLabelText('Selection end time').hasAttribute('disabled')).toBe(true);
  });
});

describe('AdReviewModal create mode category', () => {
  async function fillRequiredCreateFields(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByLabelText(/Sponsor name/), 'Morning Brew');
    await user.type(screen.getByLabelText(/Text template/), 'a'.repeat(60));
  }

  it('passes the chosen category to onCreate', async () => {
    const onCreate = vi.fn();
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();

    await fillRequiredCreateFields(user);
    await user.selectOptions(screen.getByLabelText(/Category/), 'cross_promo');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(onCreate).toHaveBeenCalledWith(
      expect.objectContaining({ category: 'cross_promo' }),
    );
  });

  it('sends null category when left as Uncategorized', async () => {
    const onCreate = vi.fn();
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();

    await fillRequiredCreateFields(user);
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(onCreate).toHaveBeenCalledWith(
      expect.objectContaining({ category: null }),
    );
  });
});

describe('AdReviewModal kept-by-category hotkeys', () => {
  it('mutes C and R on a keep marker; the buttons are hidden but keys are not', async () => {
    const { onSubmit } = renderModal({
      item: { ...ITEM, category: 'outro', actionApplied: 'keep' },
    });
    const user = userEvent.setup();
    await user.keyboard('r');
    await user.keyboard('c');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /Not ad/ })).toBeNull();
  });

  it('mutes C and R on a mark marker the same way as keep', async () => {
    const { onSubmit } = renderModal({
      item: { ...ITEM, category: 'outro', actionApplied: 'mark' },
    });
    const user = userEvent.setup();
    await user.keyboard('r');
    await user.keyboard('c');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /Not ad/ })).toBeNull();
  });
});

describe('AdReviewModal footer labels follow the category', () => {
  it('names a sponsor or uncategorized span as an ad', () => {
    renderModal();
    expect(screen.getByRole('button', { name: /Not ad/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Confirm/ }).getAttribute('title')).toBe('Confirm (C)');
  });

  it('names the category of a non-ad span instead of calling it an ad', () => {
    renderModal({ item: { ...ITEM, category: 'intro' } });
    expect(screen.queryByRole('button', { name: /Not ad/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Keep/ }).getAttribute('title')).toBe('Keep (R)');
    expect(screen.getByRole('button', { name: /^Confirm/ }).getAttribute('title')).toBe('Confirm intro (C)');
  });

  it('follows a category picked in the modal', async () => {
    const { onSubmit } = renderModal({ hasNext: true });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'self_promo');
    expect(onSubmit).toHaveBeenCalledWith({ kind: 'recategorize', category: 'self_promo' });
    expect(screen.queryByRole('button', { name: /Not ad/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Keep and next/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Confirm self-promo and next/ })).toBeTruthy();
  });
});

describe('AdReviewModal with a category the feed keeps', () => {
  const KEEP_ALL_BUT_SPONSOR = {
    sponsor: 'remove', cross_promo: 'keep', self_promo: 'keep', interaction: 'keep',
    intro: 'keep', outro: 'keep', recap: 'keep',
  };
  const KEPT_NOTE = 'Left in by its category. Change it above to cut this span.';

  beforeEach(() => {
    mockGetSettings.mockResolvedValue({ segmentCategoryActions: { value: KEEP_ALL_BUT_SPONSOR } });
  });

  it('drops both verdict buttons once the picked category is kept, and Skip becomes Next', async () => {
    const { onSubmit } = renderModal({ hasNext: true });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'intro');
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull());
    expect(screen.queryByRole('button', { name: /Keep|Not ad/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Skip/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Next' })).toBeTruthy();
    expect(screen.getByText(KEPT_NOTE)).toBeTruthy();
    // The category change is the only thing submitted; C and R are muted.
    (document.activeElement as HTMLElement | null)?.blur();
    await user.keyboard('c');
    await user.keyboard('r');
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({ kind: 'recategorize', category: 'intro' });
  });

  it('says Done when there is no next ad', async () => {
    const { onSkip } = renderModal();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'outro');
    await user.click(await screen.findByRole('button', { name: 'Close' }));
    expect(onSkip).toHaveBeenCalledTimes(1);
  });

  it('keeps the verdict buttons for a sponsor', async () => {
    renderModal({ item: { ...ITEM, category: 'sponsor' } });
    await waitFor(() => expect(mockGetSettings).toHaveBeenCalled());
    expect(await screen.findByRole('button', { name: /Not ad/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Confirm/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Skip/ })).toBeTruthy();
  });

  it('lets a feed override bring the buttons back', async () => {
    mockGetFeed.mockResolvedValue({ segmentCategoryActions: { intro: 'remove' } });
    renderModal();
    const user = userEvent.setup();
    const select = screen.getByLabelText('Segment category');
    // Outro is kept, which also proves the actions have loaded.
    await user.selectOptions(select, 'outro');
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull());
    await user.selectOptions(select, 'intro');
    expect(screen.getByRole('button', { name: /^Confirm/ }).getAttribute('title')).toBe('Confirm intro (C)');
    expect(screen.getByRole('button', { name: /Keep/ })).toBeTruthy();
  });

  it('tells a marker stamped keep to recut once its picked category is cut', async () => {
    renderModal({ item: { ...ITEM, category: 'outro', actionApplied: 'keep' } });
    const user = userEvent.setup();
    expect(screen.getByText(KEPT_NOTE)).toBeTruthy();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'sponsor');
    expect(await screen.findByText('This category is not left in. Recut the episode to apply it.')).toBeTruthy();
    // The server still refuses a verdict until that recut restamps the marker.
    expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Not ad/ })).toBeNull();
  });
});

describe('AdReviewModal marker cut despite a kept category', () => {
  const KEEP_ALL_BUT_SPONSOR = {
    sponsor: 'remove', cross_promo: 'keep', self_promo: 'keep', interaction: 'keep',
    intro: 'keep', outro: 'keep', recap: 'keep',
  };
  const KEPT_NOTE = 'Left in by its category. Change it above to cut this span.';
  const OVERRIDDEN = { ...ITEM, category: 'cross_promo' as const, actionApplied: 'remove' };

  beforeEach(() => {
    mockGetSettings.mockResolvedValue({ segmentCategoryActions: { value: KEEP_ALL_BUT_SPONSOR } });
  });

  // Let the settings and feed queries resolve so the category actions are in play.
  const settled = async () => {
    await waitFor(() => expect(mockGetSettings).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 50));
  };

  it('keeps Confirm and Reject while the category is unchanged', async () => {
    renderModal({ item: OVERRIDDEN, hasNext: true });
    await settled();
    expect(await screen.findByRole('button', { name: /^Confirm/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Keep/ })).toBeTruthy();
    expect(screen.queryByText(KEPT_NOTE)).toBeNull();
    expect(screen.getByRole('button', { name: /Skip/ })).toBeTruthy();
  });

  it('keeps the C and R hotkeys live for a beeped marker', async () => {
    const { onSubmit } = renderModal({ item: { ...OVERRIDDEN, actionApplied: 'beep' } });
    await settled();
    const user = userEvent.setup();
    await user.keyboard('r');
    expect(onSubmit).toHaveBeenCalledWith({ kind: 'reject' });
  });

  it('hides the buttons again once another kept category is picked', async () => {
    renderModal({ item: OVERRIDDEN });
    await settled();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'intro');
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull());
    expect(screen.getByText(KEPT_NOTE)).toBeTruthy();
  });

  it('keeps the buttons when a cut category is picked', async () => {
    renderModal({ item: OVERRIDDEN });
    await settled();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText('Segment category'), 'sponsor');
    expect(await screen.findByRole('button', { name: /^Confirm/ })).toBeTruthy();
    expect(screen.queryByText(KEPT_NOTE)).toBeNull();
  });

  it('still hides the buttons on a marker stamped keep', async () => {
    renderModal({ item: { ...OVERRIDDEN, actionApplied: 'keep' } });
    await settled();
    expect(screen.getByText(KEPT_NOTE)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull();
  });

  it('mutes C and R once the feed actions load and keep the unstamped category', async () => {
    const { onSubmit } = renderModal({ item: { ...ITEM, category: 'cross_promo' } });
    await settled();
    const user = userEvent.setup();
    await user.keyboard('r');
    await user.keyboard('c');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('still hides the buttons on an unstamped marker in a kept category', async () => {
    renderModal({ item: { ...ITEM, category: 'cross_promo' } });
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Confirm/ })).toBeNull());
    expect(screen.getByText(KEPT_NOTE)).toBeTruthy();
  });
});

describe('AdReviewModal set-edge-at-playhead buttons', () => {
  it('offers both edges at a tappable size, since zoomed pins are undraggable on a phone', () => {
    renderModal();
    for (const name of [/Set START/, /Set END/]) {
      const button = screen.getByRole('button', { name }) as HTMLButtonElement;
      expect(button.className).toContain('min-h-[44px]');
    }
  });

  it('keeps the span legal when the playhead sits at the very start', async () => {
    // Playhead 0 + "Set END" would otherwise collapse start and end onto each
    // other and hand the user a selection Save refuses.
    const { onSubmit } = renderModal();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Set END/ }));
    const start = screen.getByLabelText('Selection start time') as HTMLInputElement;
    const end = screen.getByLabelText('Selection end time') as HTMLInputElement;
    expect(start.value).toBe('0:00.0');
    expect(end.value).toBe('0:01.0');
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe('AdReviewModal waveform wheel zoom', () => {
  it('cancels vertical page scrolling while preserving horizontal wheel input', async () => {
    const { container } = renderModal();
    const waveform = container.querySelector('div.overflow-hidden');
    if (!waveform) throw new Error('waveform wrapper not rendered');
    const zoom = screen.getByTitle('Zoom') as HTMLInputElement;
    const initialZoom = zoom.value;

    const vertical = new WheelEvent('wheel', {
      deltaY: -100, clientX: 100, cancelable: true,
    });
    expect(waveform.dispatchEvent(vertical)).toBe(false);
    await waitFor(() => expect(zoom.value).not.toBe(initialZoom));

    const horizontal = new WheelEvent('wheel', {
      deltaX: 100, deltaY: 1, clientX: 100, cancelable: true,
    });
    expect(waveform.dispatchEvent(horizontal)).toBe(true);
  });
});

describe('AdReviewModal multi-span create', () => {
  async function enterTextModeWithSponsor(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: 'By text' }));
    const sponsor = screen.getByLabelText(/Sponsor name/);
    await user.clear(sponsor);
    await user.type(sponsor, 'Morning Brew');
  }

  it('labels the save button with the span count once more than one run exists', async () => {
    renderModal({ mode: 'create', onCreate: vi.fn() });
    const user = userEvent.setup();
    await enterTextModeWithSponsor(user);

    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));

    expect(screen.getByRole('button', { name: 'Mark ad (2 spans)' })).toBeTruthy();
  });

  it('hides the single-run char counter once multi-span, leaving the per-run preflight message', async () => {
    renderModal({ mode: 'create', onCreate: vi.fn() });
    const user = userEvent.setup();
    await enterTextModeWithSponsor(user);

    expect(screen.getByText(/\/ 50 chars min/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));

    expect(screen.queryByText(/\/ 50 chars min/)).toBeNull();
  });

  it('blocks submit and names the short run\'s time range', async () => {
    const onCreate = vi.fn();
    renderModal({ mode: 'create', onCreate });
    const user = userEvent.setup();
    await enterTextModeWithSponsor(user);

    await user.click(screen.getByRole('button', { name: 'set two runs one short' }));

    const save = screen.getByRole('button', { name: 'Mark ad (2 spans)' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(screen.getByText(/0:30\.0 - 0:40\.0 span is only 5 characters/)).toBeTruthy();

    await user.click(save);
    expect(onCreate).not.toHaveBeenCalled();
  });

  it('submits one create correction per run in time order', async () => {
    const onCreate = vi.fn().mockResolvedValue(undefined);
    const onCreateDone = vi.fn();
    renderModal({ mode: 'create', onCreate, onCreateDone });
    const user = userEvent.setup();
    await enterTextModeWithSponsor(user);

    // The double reports the later-starting run first; Save must still
    // submit in time order (10-20 before 30-40).
    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(2));
    expect(onCreate.mock.calls[0][0]).toMatchObject({ start: 10, end: 20, sponsor: 'Morning Brew' });
    expect(onCreate.mock.calls[0][1]).toEqual({ silent: true });
    expect(onCreate.mock.calls[1][0]).toMatchObject({ start: 30, end: 40, sponsor: 'Morning Brew' });
    await waitFor(() => expect(onCreateDone).toHaveBeenCalledTimes(1));
  });

  it('on partial failure, stops, keeps the modal open, and reports saved vs failed runs', async () => {
    const onCreate = vi.fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('save failed'));
    const onCreateDone = vi.fn();
    const { onClose } = renderModal({ mode: 'create', onCreate, onCreateDone });
    const user = userEvent.setup();
    await enterTextModeWithSponsor(user);

    await user.click(screen.getByRole('button', { name: 'set two valid runs' }));
    await user.click(screen.getByRole('button', { name: 'Mark ad (2 spans)' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(2));
    expect(screen.getByText('0:10.0 - 0:20.0: Saved')).toBeTruthy();
    expect(screen.getByText(/0:30\.0 - 0:40\.0: Could not save/)).toBeTruthy();
    expect(onCreateDone).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});

const HELD = { reasonLabel: 'Reviewer contradiction', approved: false };

async function typeStart(user: ReturnType<typeof userEvent.setup>, text: string) {
  const box = screen.getByLabelText('Selection start time');
  await user.clear(box);
  await user.type(box, text);
  await user.tab();
}
async function typeEnd(user: ReturnType<typeof userEvent.setup>, text: string) {
  const box = screen.getByLabelText('Selection end time');
  await user.clear(box);
  await user.type(box, text);
  await user.tab();
}

describe('AdReviewModal held editor copy', () => {
  it('held editor titles the dialog with the hold reason', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 99.5, max: 190.5 } });
    expect(screen.getByRole('heading', { name: 'Held for review: Reviewer contradiction' })).toBeTruthy();
  });

  it('held editor says the span can shrink and how far it can grow', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 40, max: 250 } });
    expect(screen.getByText(
      'You can shrink this span, or grow it by up to 60 s earlier and 60 s later. Saving approves it; it is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
  });

  it('held editor rounds the growth limit down to whole seconds', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 39.5, max: 250.5 } });
    expect(screen.getByText(
      'You can shrink this span, or grow it by up to 60 s earlier and 60 s later. Saving approves it; it is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
  });

  it('held editor with a 0.5 s window says to use Add ad instead of growing', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 99.5, max: 190.5 } });
    expect(screen.getByText(
      'You can shrink this span. To cover more audio, use Add ad. Saving approves it; it is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
  });

  it('held editor says which side cannot grow instead of 0 s', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 100, max: 250 } });
    expect(screen.getByText(
      'You can shrink this span, or grow it by up to 60 s later (it cannot grow earlier). Saving approves it; it is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
    cleanup();
    renderModal({ heldContext: HELD, boundsWindow: { min: 40, max: 190.4 } });
    expect(screen.getByText(
      'You can shrink this span, or grow it by up to 60 s earlier (it cannot grow later). Saving approves it; it is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
  });

  it('held editor states the new span and the original once moved', async () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 40, max: 250 } });
    const user = userEvent.setup();
    await typeStart(user, '105');
    expect(screen.getByText(
      'Saving keeps 1:45.0 - 3:10.0 (was 1:40.0 - 3:10.0). It is not cut until the confirmed spans are cut.',
    )).toBeTruthy();
  });

  it('held editor on an approved row says it is already confirmed', () => {
    renderModal({ heldContext: { ...HELD, approved: true }, boundsWindow: { min: 99.5, max: 190.5 } });
    expect(screen.getByText(/^Already confirmed, not cut yet\. You can shrink/)).toBeTruthy();
  });

  it('non-held editor keeps the Detected ad title', () => {
    renderModal();
    expect(screen.getByRole('heading', { name: 'Detected ad' })).toBeTruthy();
    expect(screen.getByText('Confirm will record this ad as-detected.')).toBeTruthy();
  });
});

describe('AdReviewModal boundary errors', () => {
  const win = { min: 90, max: 200 };

  it('held error tells the earliest allowed time when start is too early', async () => {
    renderModal({ boundsWindow: win, heldContext: HELD });
    const user = userEvent.setup();
    await typeStart(user, '60');
    expect(screen.getByRole('alert').textContent).toBe(
      'Start must be at or after 1:30. To cover more audio, use Add ad.');
  });

  it('held error tells the latest allowed time when end is too late', async () => {
    renderModal({ boundsWindow: win, heldContext: HELD });
    const user = userEvent.setup();
    await typeEnd(user, '260');
    expect(screen.getByRole('alert').textContent).toBe(
      'End must be at or before 3:20. To cover more audio, use Add ad.');
  });

  it('a bounds window outside the held editor keeps the detected-span error', async () => {
    renderModal({ boundsWindow: win });
    const user = userEvent.setup();
    await typeEnd(user, '260');
    expect(screen.getByRole('alert').textContent).toBe(
      'Selection must stay within the detected span (1:30.0 - 3:20.0).');
  });

  it('held error points to Add ad', async () => {
    renderModal({ boundsWindow: win, heldContext: HELD });
    const user = userEvent.setup();
    await typeEnd(user, '260');
    expect(screen.getByRole('alert').textContent).toMatch(/ To cover more audio, use Add ad\.$/);
  });

  it('error tells how to fix an end before start', async () => {
    renderModal({ boundsWindow: win });
    const user = userEvent.setup();
    await typeEnd(user, '95');
    await typeStart(user, '150');
    expect(screen.getByRole('alert').textContent).toBe(
      'Start must be before end.');
  });

  it('error tells how to fix a too-short selection', async () => {
    renderModal({ boundsWindow: win });
    const user = userEvent.setup();
    await typeEnd(user, '150');
    await typeStart(user, '149.5');
    expect(screen.getByRole('alert').textContent).toBe(
      'Selection must be at least 1s long.');
  });

  it('Confirm stays disabled while an error shows', async () => {
    renderModal({ boundsWindow: win });
    const user = userEvent.setup();
    await typeStart(user, '60');
    const confirm = screen.getByRole('button', { name: /^Confirm/ }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
  });
});

describe('AdReviewModal exact-time inputs', () => {
  it('labels the start and end boxes', () => {
    renderModal();
    expect(screen.getByText('Start (m:ss or seconds)')).toBeTruthy();
    expect(screen.getByText('End (m:ss or seconds)')).toBeTruthy();
  });

  it('shows the allowed range before any error', () => {
    renderModal({ boundsWindow: { min: 90, max: 200 } });
    expect(screen.getByTestId('bounds-range').textContent).toBe('Allowed: 1:30 - 3:20');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('keeps a tenth when a limit is not a whole second, rounded inward', () => {
    renderModal({ boundsWindow: { min: 89.5, max: 200.5 } });
    expect(screen.getByTestId('bounds-range').textContent).toBe('Allowed: 1:29.5 - 3:20.5');
  });

  it('never shows a lower limit above what the server accepts', () => {
    renderModal({ boundsWindow: { min: 58.6, max: 200.04 } });
    expect(screen.getByTestId('bounds-range').textContent).toBe('Allowed: 0:58.6 - 3:20');
  });

  it('shows no allowed range without a window', () => {
    renderModal();
    expect(screen.queryByTestId('bounds-range')).toBeNull();
  });

  it('Reset to original restores both boundaries and clears the error', async () => {
    renderModal({ boundsWindow: { min: 90, max: 200 } });
    const user = userEvent.setup();
    expect(screen.queryByTestId('reset-bounds')).toBeNull();
    await typeStart(user, '60');
    await typeEnd(user, '150');
    expect(screen.getByRole('alert')).toBeTruthy();
    await user.click(screen.getByTestId('reset-bounds'));
    expect((screen.getByLabelText('Selection start time') as HTMLInputElement).value).toBe('1:40.0');
    expect((screen.getByLabelText('Selection end time') as HTMLInputElement).value).toBe('3:10.0');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByTestId('reset-bounds')).toBeNull();
  });

  it('typing seconds commits on Enter', async () => {
    renderModal({ boundsWindow: { min: 90, max: 200 } });
    const user = userEvent.setup();
    const box = screen.getByLabelText('Selection end time') as HTMLInputElement;
    await user.clear(box);
    await user.type(box, '150{Enter}');
    await waitFor(() => expect(box.value).toBe('2:30.0'));
    expect(screen.getByText('(originally 1:40.0 - 3:10.0)')).toBeTruthy();
  });
});

describe('AdReviewModal held save buttons', () => {
  const win = { min: 90, max: 200 };

  it('held editor offers Confirm and an extra Save, cut later', () => {
    renderModal({ heldContext: HELD, boundsWindow: win });
    expect(screen.getByRole('button', { name: /^Confirm/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save, cut later' })).toBeTruthy();
  });

  it('Confirm submits without cutLater so the host keeps the one-tap chain', async () => {
    const { onSubmit } = renderModal({ heldContext: HELD, boundsWindow: win });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /^Confirm/ }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0].kind).toBe('confirm');
    expect(onSubmit.mock.calls[0][0].cutLater).toBeUndefined();
  });

  it('Save, cut later on a moved span submits the adjusted bounds with cutLater', async () => {
    const { onSubmit } = renderModal({ heldContext: HELD, boundsWindow: win });
    const user = userEvent.setup();
    await typeStart(user, '105');
    await user.click(screen.getByRole('button', { name: 'Save, cut later' }));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining(
      { kind: 'adjust', adjustedStart: 105, adjustedEnd: 190, cutLater: true }));
  });

  it('Save, cut later submits a plain confirm with cutLater', async () => {
    const { onSubmit } = renderModal({ heldContext: HELD, boundsWindow: win });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Save, cut later' }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ kind: 'confirm', cutLater: true });
  });

  it('lists a +/-0.5 s window (widening off) as the allowed range', () => {
    renderModal({ heldContext: HELD, boundsWindow: { min: 99.5, max: 190.5 } });
    expect(screen.getByTestId('bounds-range').textContent).toBe('Allowed: 1:39.5 - 3:10.5');
  });

  it('non-held editor has no Save, cut later', () => {
    renderModal();
    expect(screen.getByRole('button', { name: /^Confirm/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Save, cut later' })).toBeNull();
  });
});

describe('AdReviewModal waveform states', () => {
  it('shows the loading line while peaks are pending', () => {
    peaksState.value = { peaks: null, peakResolutionMs: 100, peaksError: null };
    renderModal();
    expect(screen.getByText('Loading waveform...')).toBeTruthy();
    expect(screen.queryByText(/Could not load waveform/)).toBeNull();
  });

  it('shows the error with a Retry and no server text', () => {
    peaksState.value = { peaks: null, peakResolutionMs: 100, peaksError: 'boom' };
    renderModal();
    expect(screen.getByText('Could not load waveform. Try again.')).toBeTruthy();
    expect(screen.queryByText(/boom/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('Retry refetches the waveform', async () => {
    peaksState.value = { peaks: null, peakResolutionMs: 100, peaksError: 'boom' };
    renderModal();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(peaksState.retry).toHaveBeenCalledTimes(1);
  });

  it('Retry leaves the window and the pins where the user put them', async () => {
    peaksState.value = { peaks: null, peakResolutionMs: 100, peaksError: 'boom' };
    renderModal();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Set END/ }));
    const read = () => [
      (screen.getByLabelText('Selection start time') as HTMLInputElement).value,
      (screen.getByLabelText('Selection end time') as HTMLInputElement).value,
      (screen.getByLabelText('Waveform window position') as HTMLInputElement).value,
    ];
    const moved = read();
    expect(moved[1]).toBe('0:01.0');
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(read()).toEqual(moved);
  });
});

describe('AdReviewModal single-span mode', () => {
  const spanItem: AdReviewItem = { ...ITEM, start: 100, end: 160, sponsor: null, reason: null, confidence: null, detectionStage: null };

  function renderSpan(onSaveSpan = vi.fn().mockResolvedValue(undefined)) {
    const view = renderModal({ item: spanItem, mode: 'span', onSaveSpan });
    return { onSaveSpan, ...view };
  }

  it('offers one region, no ad metadata controls and a Save audio action', () => {
    renderSpan();
    expect(screen.getByRole('dialog', { name: 'Edit edges' })).toBeDefined();
    expect(screen.getByRole('heading', { name: 'Edit edges' })).toBeDefined();
    expect(screen.getByRole('heading', { name: 'Edit edges' }).className).not.toContain('hidden');
    expect(screen.getByRole('button', { name: 'Save audio' })).toBeDefined();
    expect(screen.getByText("Save audio rebuilds this pattern's audio from the selection.")).toBeDefined();
    for (const name of [/Split/, /Skip/, /Confirm/, /Not an ad/, /Add new ad/, 'Processed', 'Original']) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
    expect(screen.queryByLabelText('Segment category')).toBeNull();
    expect(screen.queryByText(/Sponsor/)).toBeNull();
  });

  it('saves the adjusted span and nothing else', async () => {
    const { onSaveSpan, onSubmit } = renderSpan();
    const user = userEvent.setup();
    const start = screen.getByLabelText('Selection start time');
    await user.clear(start);
    await user.type(start, '1:45');
    await user.tab();
    await user.click(screen.getByRole('button', { name: 'Save audio' }));
    expect(onSaveSpan).toHaveBeenCalledWith({ start: 105, end: 160 });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('shows the failure beside the action and stays open', async () => {
    const { onClose } = renderSpan(vi.fn().mockRejectedValue(new Error('That audio is not distinctive enough to match reliably.')));
    await userEvent.click(screen.getByRole('button', { name: 'Save audio' }));
    expect((await screen.findByRole('alert')).textContent).toContain('not distinctive enough');
    expect(screen.getByRole('button', { name: 'Save audio' })).toBeDefined();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('blocks a span over ten minutes', async () => {
    const { onSaveSpan } = renderSpan();
    const user = userEvent.setup();
    const end = screen.getByLabelText('Selection end time');
    await user.clear(end);
    await user.type(end, '15:00');
    await user.tab();
    expect(screen.getByText('Selection must be at most 600s long.')).toBeDefined();
    expect((screen.getByRole('button', { name: 'Save audio' }) as HTMLButtonElement).disabled).toBe(true);
    expect(onSaveSpan).not.toHaveBeenCalled();
  });

  it('ignores the review hotkeys', async () => {
    const { onSubmit, onSkip } = renderSpan();
    screen.getByRole('dialog').focus();
    await userEvent.keyboard('crs');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(onSkip).not.toHaveBeenCalled();
  });
});
