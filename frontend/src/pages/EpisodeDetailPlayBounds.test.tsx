/**
 * Audition bounds: the play button plays the span the row displays, from original audio. Plain markers use
 * start/end; reviewer-adjusted markers use reviewer_original_start/end. The audition hook is mocked to
 * capture toggle() args.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';

const toggleSpy = vi.fn();
vi.mock('../hooks/useAuditionPlayer', () => ({
  useAuditionPlayer: () => ({
    playingKey: null,
    toggle: toggleSpy,
    stop: vi.fn(),
    audioElement: <audio data-testid="mock-audition-audio" />,
  }),
}));

vi.mock('../api/feeds', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/feeds')>();
  return {
    ...mod,
    getEpisode: vi.fn(),
    getFeed: vi.fn().mockResolvedValue({ slug: 'test-feed', title: 'Feed', artworkUrl: null }),
  };
});
vi.mock('../components/AdEditor', () => ({
  default: () => <div data-testid="ad-editor" />,
}));
vi.mock('../components/CueDetectionsSection', () => ({
  default: () => null,
}));
vi.mock('../components/CueCandidatesSection', () => ({
  default: () => null,
}));
vi.mock('react-router', async (importOriginal) => {
  const mod = await importOriginal<typeof import('react-router')>();
  return {
    ...mod,
    useParams: () => ({ slug: 'test-feed', episodeId: 'ep-1' }),
    useSearchParams: () => [new URLSearchParams(), () => {}],
    useLocation: () => ({ hash: '', key: 'default', search: '', pathname: '' }),
    Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
  };
});

import EpisodeDetail from './EpisodeDetail';
import { getEpisode } from '../api/feeds';

function renderWith(adMarker: Record<string, unknown>) {
  (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue({
    id: 'ep-1',
    title: 'Test Episode',
    published: '2026-01-01T00:00:00Z',
    status: 'completed',
    hasOriginalAudio: true,
    corrections: [],
    pendingReviewMarkers: [],
    adMarkers: [adMarker],
  });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EpisodeDetail />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  toggleSpy.mockClear();
});

describe('Detected ads: audition plays the displayed timeframe', () => {
  it('plays start/end for a plain marker', async () => {
    renderWith({ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' });
    fireEvent.click(await screen.findByRole('button', { name: 'Play this ad' }));
    expect(toggleSpy).toHaveBeenCalledTimes(1);
    const [, , start, end] = toggleSpy.mock.calls[0];
    expect(start).toBe(10);
    expect(end).toBe(40);
  });

  it('plays the reviewed pre-trim span for an adjusted marker', async () => {
    renderWith({
      start: 3895.8, end: 3929.9, confidence: 0.95, detection_stage: 'dai_differential',
      reviewer_verdict: 'adjust',
      reviewer_original_start: 3872.9, reviewer_original_end: 3933.3,
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Play this ad' }));
    const [, , start, end] = toggleSpy.mock.calls[0];
    expect(start).toBe(3872.9);
    expect(end).toBe(3933.3);
  });
  it('shows the pre-review span and Reviewer line when a person has not confirmed it', async () => {
    renderWith({
      start: 3716.59, end: 3791.92, confidence: 0.95, detection_stage: 'claude',
      reviewer_verdict: 'adjust',
      reviewer_original_start: 3704.48, reviewer_original_end: 3791.92,
    });
    expect(await screen.findByText('1:01:44 - 1:03:11')).toBeTruthy();
    expect(screen.getByText('Reviewer: adjusted')).toBeTruthy();
    expect(screen.getByText((_, el) => el?.tagName === 'P' && el.textContent === 'Reviewer: 1:01:56 - 1:03:11')).toBeTruthy();
    expect(screen.queryByText(/Confirmed by you/)).toBeNull();
  });

  describe('user-confirmed reviewer-adjusted marker', () => {
    const confirmed = {
      start: 3716.59, end: 3791.92, confidence: 0.95, detection_stage: 'claude',
      reviewer_verdict: 'adjust',
      reviewer_original_start: 3704.48, reviewer_original_end: 3791.92,
      reviewer_locked_start: 3662.56, reviewer_locked_end: 3791.92,
      validation: {
        decision: 'ACCEPT', adjusted_confidence: 0.95, flags: ['INFO: User confirmed as ad'],
        confirmed_span: { start: 3716.59, end: 3791.92 },
      },
    };

    it('shows and plays the applied span, drops the badge, and notes the reviewer span', async () => {
      renderWith(confirmed);
      expect((await screen.findAllByText('1:01:56 - 1:03:11', { selector: 'span.font-mono' })).length).toBeGreaterThanOrEqual(1);
      expect(screen.queryByText('Reviewer: adjusted')).toBeNull();
      const line = screen.getByText(/Confirmed by you:/);
      expect(line.textContent).toBe('Confirmed by you: 1:01:56 - 1:03:11 Reviewer had 1:01:02 - 1:03:11.');
      fireEvent.click(screen.getByRole('button', { name: 'Play this ad' }));
      const [, , start, end] = toggleSpy.mock.calls[0];
      expect(start).toBe(3716.59);
      expect(end).toBe(3791.92);
    });

    it('omits the Reviewer had note when the spans match', async () => {
      renderWith({
        ...confirmed,
        reviewer_locked_start: 3716.6, reviewer_locked_end: 3791.9,
      });
      const line = await screen.findByText(/Confirmed by you:/);
      expect(line.textContent).toBe('Confirmed by you: 1:01:56 - 1:03:11');
      expect(screen.queryByText(/Reviewer had/)).toBeNull();
    });
  });
});
