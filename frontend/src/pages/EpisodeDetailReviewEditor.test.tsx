/**
 * "Open in editor" on Held for Review and Detections Not Cut rows (#563): button shown only when original
 * audio is retained; AdReviewModal opens with the marker bounds (reviewer proposals seed correctedBounds);
 * onSubmit maps adjust/confirm/reject/recategorize (adjusted bounds clamped to the backend's +/-0.5s
 * window); a held-row confirm that completes the review set chains a recut, rejected rows never do.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import EpisodeDetail from './EpisodeDetail';
import type { EpisodeDetail as EpisodeDetailType } from '../api/types';

// Bounds the AdReviewModal stub's adjust button submits; set per test.
const adjustBounds = vi.hoisted(() => ({ start: 0, end: 0 }));

// react-router stubs
vi.mock('react-router', () => ({
  useParams: () => ({ slug: 'test-feed', episodeId: 'ep-1' }),
  useSearchParams: () => [new URLSearchParams(), () => {}],
  useLocation: () => ({ hash: '', key: 'default', search: '', pathname: '' }),
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));

// Stub heavy child components that are not under test.
vi.mock('../components/AdEditor', () => ({
  default: () => <div data-testid="ad-editor" />,
}));
vi.mock('../components/AdReviewModal', () => ({
  default: ({ item, onSubmit, onClose, boundsWindow, heldContext }: {
    item: {
      start: number;
      end: number;
      correctedBounds: { start: number; end: number } | null;
      category?: string | null;
      actionApplied?: string | null;
    };
    onSubmit: (s: {
      kind: 'confirm' | 'reject' | 'adjust' | 'recategorize';
      adjustedStart?: number;
      adjustedEnd?: number;
      category?: string | null;
      cutLater?: boolean;
    }) => void;
    onClose: () => void;
    boundsWindow?: { min: number; max: number };
    heldContext?: { reasonLabel: string; approved: boolean };
  }) => (
    <div
      data-testid="ad-review-modal"
      data-item-start={item.start}
      data-item-end={item.end}
      data-item-corrected-start={item.correctedBounds?.start ?? ''}
      data-item-corrected-end={item.correctedBounds?.end ?? ''}
      data-item-category={item.category ?? ''}
      data-item-action={item.actionApplied ?? ''}
      data-bounds-min={boundsWindow?.min ?? ''}
      data-bounds-max={boundsWindow?.max ?? ''}
      data-held-label={heldContext?.reasonLabel ?? ''}
      data-held-approved={heldContext ? String(heldContext.approved) : ''}
    >
      <button data-testid="modal-confirm" onClick={() => onSubmit({ kind: 'confirm' })}>
        confirm
      </button>
      <button
        data-testid="modal-save-cut-later"
        onClick={() => onSubmit({ kind: 'confirm', cutLater: true })}
      >
        save, cut later
      </button>
      <button
        data-testid="modal-adjust"
        onClick={() => onSubmit({
          kind: 'adjust',
          adjustedStart: adjustBounds.start,
          adjustedEnd: adjustBounds.end,
        })}
      >
        adjust
      </button>
      <button
        data-testid="modal-recategorize"
        onClick={() => onSubmit({ kind: 'recategorize', category: 'self_promo' })}
      >
        recategorize
      </button>
      <button data-testid="modal-reject" onClick={() => onSubmit({ kind: 'reject' })}>
        reject
      </button>
      <button data-testid="modal-close" onClick={onClose}>
        close
      </button>
    </div>
  ),
}));
vi.mock('../components/PatternLink', () => ({
  default: ({ reason }: { reason: string }) => <span>{reason}</span>,
}));
vi.mock('../components/CollapsibleSection', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/CollapsibleSection')>();
  return {
    useCollapsibleOpen: actual.useCollapsibleOpen,
    default: ({ title, children }: { title: string; children: React.ReactNode }) => (
      <div>
        <div>{title}</div>
        {children}
      </div>
    ),
  };
});
vi.mock('../components/CueDetectionsSection', () => ({
  default: () => <div data-testid="cue-detections" />,
}));
vi.mock('../components/CueCandidatesSection', () => ({
  default: () => <div data-testid="cue-candidates" />,
}));
vi.mock('../components/PrevNextLink', () => ({
  default: () => null,
}));
vi.mock('../components/LoadingSpinner', () => ({
  default: () => <div data-testid="spinner" />,
}));
vi.mock('../components/Artwork', () => ({
  default: ({ alt }: { alt: string }) => <img alt={alt} />,
}));

vi.mock('../hooks/useLocalStorageState', () => ({
  useLocalStorageState: (_key: string, initial: unknown) => [initial, vi.fn()],
  readStoredValue: (_key: string, fallback: unknown) => fallback,
}));

vi.mock('../utils/confidence', () => ({
  formatConfidence: () => '95%',
  formatConfidenceTitle: () => undefined,
}));

// Mutable mutation stubs; reassigned per test.
const mockSubmitCorrection = vi.fn();
const mockReprocessEpisode = vi.fn();
const mockDeleteEpisodeCorrection = vi.fn();

vi.mock('../api/feeds', () => ({
  getEpisode: vi.fn(),
  getFeed: vi.fn(),
  getOriginalSegments: vi.fn(),
  getFinalSegments: vi.fn(),
  reprocessEpisode: (...args: unknown[]) => mockReprocessEpisode(...args),
  regenerateChapters: vi.fn(),
  episodeOriginalUrl: (slug: string, episodeId: string) =>
    `/api/v1/feeds/${slug}/episodes/${episodeId}/original.mp3`,
  downloadEpisodeAudio: vi.fn(),
}));

vi.mock('../api/patterns', () => ({
  submitCorrection: (...args: unknown[]) => mockSubmitCorrection(...args),
  deleteEpisodeCorrection: (...args: unknown[]) => mockDeleteEpisodeCorrection(...args),
}));

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

const heldMarker = {
  start: 120,
  end: 360,
  confidence: 0.95,
  reason: 'sponsor match',
  held_for_review: true,
  hold_reason: 'reviewer_contradiction' as const,
};

const heldMarkerWithProposal = {
  ...heldMarker,
  reviewer_proposed_start: 130,
  reviewer_proposed_end: 300,
};

const rejectedMarker = {
  start: 700,
  end: 760,
  confidence: 0.6,
  reason: 'validator reject',
};

function makeEpisode(overrides: Partial<EpisodeDetailType> = {}): EpisodeDetailType {
  return {
    id: 'ep-1',
    title: 'Test Episode',
    published: '2026-01-01T00:00:00Z',
    status: 'completed',
    hasOriginalAudio: true,
    corrections: [],
    pendingReviewMarkers: [heldMarker],
    ...overrides,
  } as EpisodeDetailType;
}

import { getEpisode, getFeed } from '../api/feeds';

function renderDetail(ep: EpisodeDetailType) {
  const client = makeClient();
  (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue(ep);
  (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({ slug: 'test-feed', title: 'Feed', artworkUrl: null });
  return render(
    <QueryClientProvider client={client}>
      <EpisodeDetail />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mockSubmitCorrection.mockReset();
  mockReprocessEpisode.mockReset();
  mockDeleteEpisodeCorrection.mockReset();
  mockSubmitCorrection.mockResolvedValue({});
  mockReprocessEpisode.mockResolvedValue({});
  mockDeleteEpisodeCorrection.mockResolvedValue(undefined);
  adjustBounds.start = 0;
  adjustBounds.end = 0;
});

describe('Open in editor: held rows', () => {
  it('opens the modal with marker bounds and reviewer proposals as correctedBounds', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarkerWithProposal] }));

    const btn = await screen.findByTestId('open-editor-held-0');
    await user.click(btn);

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-start')).toBe('120');
    expect(modal.getAttribute('data-item-end')).toBe('360');
    expect(modal.getAttribute('data-item-corrected-start')).toBe('130');
    expect(modal.getAttribute('data-item-corrected-end')).toBe('300');
    expect(modal.getAttribute('data-bounds-min')).toBe('119.5');
    expect(modal.getAttribute('data-bounds-max')).toBe('360.5');
  });

  it('passes the marker category and applied action, so the editor starts on them', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{ ...heldMarker, category: 'self_promo', actionApplied: 'remove' }],
    }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-category')).toBe('self_promo');
    expect(modal.getAttribute('data-item-action')).toBe('remove');
  });

  it('leaves correctedBounds null when the marker has no reviewer proposals', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-corrected-start')).toBe('');
    expect(modal.getAttribute('data-item-corrected-end')).toBe('');
  });

  it('leaves correctedBounds null when the reviewer proposal does not overlap the held span', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, reviewer_proposed_start: 400, reviewer_proposed_end: 500 },
    ] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-corrected-start')).toBe('');
    expect(modal.getAttribute('data-item-corrected-end')).toBe('');
  });

  it('maps an in-range adjust submit to a trimmed confirm and unmounts the modal', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    adjustBounds.start = 125;
    adjustBounds.end = 350;
    await user.click(screen.getByTestId('modal-adjust'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [slug, episodeId, payload] = mockSubmitCorrection.mock.calls[0] as [
      string, string, { type: string; adjusted_start?: number; adjusted_end?: number },
    ];
    expect(slug).toBe('test-feed');
    expect(episodeId).toBe('ep-1');
    expect(payload.type).toBe('confirm');
    expect(payload.adjusted_start).toBe(125);
    expect(payload.adjusted_end).toBe(350);
    expect(screen.queryByTestId('ad-review-modal')).toBeNull();
  });

  it('clamps out-of-range adjusted bounds to the +/-0.5s tolerance window', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    adjustBounds.start = heldMarker.start - 5;
    adjustBounds.end = heldMarker.end + 5;
    await user.click(screen.getByTestId('modal-adjust'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [
      string, string, { adjusted_start?: number; adjusted_end?: number },
    ];
    expect(payload.adjusted_start).toBe(heldMarker.start - 0.5);
    expect(payload.adjusted_end).toBe(heldMarker.end + 0.5);
  });

  it('passes the payload allowedBounds as boundsWindow', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, allowedBounds: { min: 60, max: 420.5 } },
    ] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-bounds-min')).toBe('60');
    expect(modal.getAttribute('data-bounds-max')).toBe('420.5');
  });

  it('submits a widened span clamped to the payload allowedBounds', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, allowedBounds: { min: 60, max: 420.5 } },
    ] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    adjustBounds.start = 100;
    adjustBounds.end = 500;
    await user.click(screen.getByTestId('modal-adjust'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [
      string, string, { adjusted_start?: number; adjusted_end?: number },
    ];
    expect(payload.adjusted_start).toBe(100);
    expect(payload.adjusted_end).toBe(420.5);
  });

  it('shows the server window as is when widening is off (reviewed span +/- 0.5 s)', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, allowedBounds: { min: heldMarker.start - 0.5, max: heldMarker.end + 0.5 } },
    ] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-bounds-min')).toBe('119.5');
    expect(modal.getAttribute('data-bounds-max')).toBe('360.5');
  });

  it('falls back to +/-0.5 s when allowedBounds is absent', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-bounds-min')).toBe('119.5');
    expect(modal.getAttribute('data-bounds-max')).toBe('360.5');
  });

  it('tells the editor why the marker is held', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-held-label')).toBe('Reviewer contradiction');
    expect(modal.getAttribute('data-held-approved')).toBe('false');
  });

  it('maps reject to a reject correction', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-reject'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, { type: string }];
    expect(payload.type).toBe('reject');
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
    expect(screen.queryByTestId('ad-review-modal')).toBeNull();
  });

  it('maps confirm to a plain confirm with no adjusted bounds', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-confirm'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [
      string, string, { type: string; adjusted_start?: number; adjusted_end?: number },
    ];
    expect(payload.type).toBe('confirm');
    expect(payload.adjusted_start).toBeUndefined();
    expect(payload.adjusted_end).toBeUndefined();
  });

  it('maps a category change to a recategorize correction and keeps the modal open', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-recategorize'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [
      string, string, { type: string; category?: string },
    ];
    expect(payload.type).toBe('recategorize');
    expect(payload.category).toBe('self_promo');
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
    expect(screen.getByTestId('ad-review-modal')).toBeTruthy();
  });

  it('held confirm that completes the review set chains a one-tap recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-confirm'));

    await waitFor(() =>
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut'));
  });

  it('Save, cut later on the last open held span does not recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-save-cut-later'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });

  it('close button unmounts the modal without submitting', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-close'));

    expect(screen.queryByTestId('ad-review-modal')).toBeNull();
    expect(mockSubmitCorrection).not.toHaveBeenCalled();
  });
});

describe('Held rows: server-clipped usableProposal', () => {
  // The raw proposal reaches into an already-cut neighbour at 359.8-560.7.
  const clipped = {
    ...heldMarker,
    start: 259.616,
    end: 359.8,
    reviewer_proposed_start: 257.4,
    reviewer_proposed_end: 419.856,
    allowedBounds: { min: 256.9, max: 359.8 },
    usableProposal: { start: 257.4, end: 359.8 },
  };
  type Posted = { type: string; adjusted_start?: number; adjusted_end?: number };

  it('seeds the modal correctedBounds from usableProposal, not the raw proposal', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [clipped] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-corrected-start')).toBe('257.4');
    expect(modal.getAttribute('data-item-corrected-end')).toBe('359.8');
  });

  it('leaves correctedBounds null and hides the trimmed button when usableProposal is null', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarkerWithProposal, usableProposal: null },
    ] }));

    await screen.findByTestId('held-for-review-section');
    expect(screen.queryByTestId('approve-trimmed-0')).toBeNull();
    await user.click(screen.getByTestId('open-editor-held-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-corrected-start')).toBe('');
    expect(modal.getAttribute('data-item-corrected-end')).toBe('');
  });

  it('posts the usableProposal bounds from the row button and labels it as an adjustment', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [clipped] }));

    const btn = await screen.findByTestId('approve-trimmed-0');
    expect(btn.textContent).toMatch(/^Confirm adjusted \(/);
    expect(btn.getAttribute('title')).toContain('including audio past this marker');
    await user.click(btn);

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, Posted];
    expect(payload.type).toBe('confirm');
    expect(payload.adjusted_start).toBe(257.4);
    expect(payload.adjusted_end).toBe(359.8);
  });

  it('labels a pure trim "Confirm trimmed" with the shrink-only title', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, usableProposal: { start: 130, end: 300 } },
    ] }));

    const btn = await screen.findByTestId('approve-trimmed-0');
    expect(btn.textContent).toMatch(/^Confirm trimmed \(/);
    expect(btn.getAttribute('title')).toContain('Cut only the part the reviewer marked as ad');
    await user.click(btn);

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, Posted];
    expect(payload.adjusted_start).toBe(130);
    expect(payload.adjusted_end).toBe(300);
  });

  it('falls back to the raw overlapping proposal when the backend sends no usableProposal', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarkerWithProposal] }));

    const btn = await screen.findByTestId('approve-trimmed-0');
    expect(btn.textContent).toMatch(/^Confirm trimmed \(/);
    await user.click(btn);

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, Posted];
    expect(payload.adjusted_start).toBe(130);
    expect(payload.adjusted_end).toBe(300);
  });
});

describe('Open in editor: rejected rows', () => {
  it('renders the button and maps confirm to a confirm correction without recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [rejectedMarker],
    }));

    await user.click(await screen.findByTestId('open-editor-rejected-0'));

    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-start')).toBe('700');
    await user.click(screen.getByTestId('modal-confirm'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, { type: string }];
    expect(payload.type).toBe('confirm');
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });
});

describe('Open in editor: no original audio', () => {
  it('hides the button on both row types', async () => {
    renderDetail(makeEpisode({
      hasOriginalAudio: false,
      pendingReviewMarkers: [heldMarker],
      rejectedAdMarkers: [rejectedMarker],
    }));

    await screen.findByTestId('held-for-review-section');
    expect(screen.queryByTestId('open-editor-held-0')).toBeNull();
    expect(screen.queryByTestId('open-editor-rejected-0')).toBeNull();
  });
});

describe('Open in editor: decided rows', () => {
  it('hides the button on an approved held row and a confirmed rejected row', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{ ...heldMarker, approved: true }],
      rejectedAdMarkers: [rejectedMarker],
      corrections: [{
        id: 1,
        correction_type: 'confirm' as const,
        original_bounds: { start: rejectedMarker.start, end: rejectedMarker.end },
        created_at: '2026-01-02T00:00:00Z',
      }],
    }));

    await screen.findByTestId('held-for-review-section');
    expect(screen.queryByTestId('open-editor-held-0')).toBeNull();
    expect(screen.queryByTestId('open-editor-rejected-0')).toBeNull();
  });

  it('allows reopening, confirming, and removing a false_positive correction on a rejected row', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [rejectedMarker],
      corrections: [{
        id: 7,
        correction_type: 'false_positive' as const,
        original_bounds: { start: rejectedMarker.start, end: rejectedMarker.end },
        created_at: '2026-01-02T00:00:00Z',
      }],
    }));

    expect(await screen.findByRole('button', { name: 'Confirm' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Not ad' })).toBeNull();

    await user.click(screen.getByTestId('open-editor-rejected-0'));
    await user.click(screen.getByTestId('modal-confirm'));
    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect((mockSubmitCorrection.mock.calls[0] as [string, string, { type: string }])[2].type).toBe('confirm');

    await user.click(screen.getByTestId('remove-correction-rejected-0'));
    await waitFor(() => expect(mockDeleteEpisodeCorrection).toHaveBeenCalledWith('test-feed', 'ep-1', 7));
  });

  it('offers Recut now and Remove correction on a confirmed rejected row', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [rejectedMarker],
      corrections: [{
        id: 9,
        correction_type: 'confirm' as const,
        original_bounds: { start: rejectedMarker.start, end: rejectedMarker.end },
        created_at: '2026-01-02T00:00:00Z',
      }],
    }));

    await user.click(await screen.findByRole('button', { name: 'Recut now' }));
    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut'));

    await user.click(screen.getByTestId('remove-correction-rejected-0'));
    await waitFor(() => expect(mockDeleteEpisodeCorrection).toHaveBeenCalledWith('test-feed', 'ep-1', 9));
  });

  it('shows an error alert when deleting a correction fails', async () => {
    const user = userEvent.setup();
    mockDeleteEpisodeCorrection.mockRejectedValueOnce(new Error('Server refused delete'));
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [rejectedMarker],
      corrections: [{
        id: 11,
        correction_type: 'false_positive' as const,
        original_bounds: { start: rejectedMarker.start, end: rejectedMarker.end },
        created_at: '2026-01-02T00:00:00Z',
      }],
    }));

    await user.click(await screen.findByTestId('remove-correction-rejected-0'));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Server refused delete');
  });

  it('keeps the pencil on an approved held row only when the server allows a wider window', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, approved: true, allowedBounds: { min: heldMarker.start - 60, max: heldMarker.end + 60 } },
    ] }));

    await screen.findByTestId('held-for-review-section');
    const user = userEvent.setup();
    await user.click(screen.getByTestId('open-editor-held-0'));
    const modal = screen.getByTestId('ad-review-modal');
    expect(modal.getAttribute('data-item-start')).toBe('120');
    expect(modal.getAttribute('data-held-approved')).toBe('true');
  });

  it('hides the button on a held row rejected by a correction, even with a wide window', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [
        { ...heldMarker, allowedBounds: { min: heldMarker.start - 60, max: heldMarker.end + 60 } },
      ],
      corrections: [{
        id: 2,
        correction_type: 'false_positive' as const,
        original_bounds: { start: heldMarker.start, end: heldMarker.end },
        created_at: '2026-01-02T00:00:00Z',
      }],
    }));

    await screen.findByTestId('held-for-review-section');
    expect(screen.queryByTestId('open-editor-held-0')).toBeNull();
  });
});

describe('Open in editor: confirm and save, cut later', () => {
  const second = { ...heldMarker, start: 600, end: 700 };

  it('confirm on a reopened approved span does not recut while another span is open', async () => {
    const user = userEvent.setup();
    const wide = { min: heldMarker.start - 60, max: heldMarker.end + 60 };
    renderDetail(makeEpisode({ pendingReviewMarkers: [
      { ...heldMarker, approved: true, allowedBounds: wide }, second,
    ] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-confirm'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });

  it('confirm with two held rows left does not recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [heldMarker, second] }));

    await user.click(await screen.findByTestId('open-editor-held-0'));
    await user.click(screen.getByTestId('modal-confirm'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });
});
