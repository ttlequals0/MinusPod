import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SponsorBlockVoteButtons from './SponsorBlockVoteButtons';
import SponsorBlockDownvoteOffer from './SponsorBlockDownvoteOffer';
import { SponsorBlockStatsPanel } from './SponsorBlockStatsPanel';
import type { SbVote } from '../api/types';
import type { SponsorBlockStats } from '../api/stats';
import { MemoryRouter } from 'react-router';

const mockVote = vi.fn();
vi.mock('../api/feeds', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/feeds')>()),
  voteOnSponsorBlockSegment: (...a: unknown[]) => mockVote(...a),
}));

const sent = (vote: 'up' | 'down'): SbVote => ({ vote, status: 'sent', httpStatus: 200, detail: null, at: '2026-12-01T00:00:00Z', origin: 'manual' });

function wrap(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}

const buttons = (vote: SbVote | null, blockReason: 'disabled' | 'no_user_id' | null = null) =>
  <SponsorBlockVoteButtons slug="example-podcast" episodeId="a1b2c3d4e5f6" uuid="u1" vote={vote} blockReason={blockReason} />;

beforeEach(() => {
  vi.clearAllMocks();
  mockVote.mockResolvedValue(sent('up'));
});

describe('SponsorBlockVoteButtons', () => {
  it('renders the visible SponsorBlock vote label', () => {
    wrap(buttons(null));
    expect(screen.getByText('SponsorBlock vote')).not.toBeNull();
  });

  it('sends an upvote at once', async () => {
    const user = userEvent.setup();
    wrap(buttons(null));
    await user.click(screen.getByRole('button', { name: 'Upvote this segment' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith('example-podcast', 'a1b2c3d4e5f6', 'u1', 'up'));
  });

  it('asks before a downvote and sends nothing until confirmed', async () => {
    const user = userEvent.setup();
    wrap(buttons(null));
    await user.click(screen.getByRole('button', { name: 'Downvote this segment' }));
    expect(mockVote).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Downvote' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith('example-podcast', 'a1b2c3d4e5f6', 'u1', 'down'));
  });

  it('marks a sent vote as pressed and inert', () => {
    wrap(buttons(sent('down')));
    const down = screen.getByRole('button', { name: 'Downvote this segment' }) as HTMLButtonElement;
    expect(down.getAttribute('aria-pressed')).toBe('true');
    expect(down.disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Upvote this segment' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('lets a failed vote be retried', () => {
    wrap(buttons({ ...sent('up'), status: 'failed', httpStatus: 502 }));
    expect(screen.getByText(/was not sent/)).not.toBeNull();
    expect((screen.getByRole('button', { name: 'Upvote this segment' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('disables both buttons with the reason when voting is blocked', () => {
    wrap(buttons(null, 'disabled'));
    for (const name of ['Upvote this segment', 'Downvote this segment']) {
      const b = screen.getByRole('button', { name }) as HTMLButtonElement;
      expect(b.disabled).toBe(true);
      expect(b.title).toMatch(/voting is off/);
    }
  });

  it('shows the error when the vote fails', async () => {
    mockVote.mockRejectedValue(new Error('SponsorBlock refused'));
    const user = userEvent.setup();
    wrap(buttons(null));
    await user.click(screen.getByRole('button', { name: 'Upvote this segment' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/SponsorBlock refused/);
  });
});

describe('SponsorBlockDownvoteOffer', () => {
  it('sends a downvote only when pressed, and Not now dismisses', async () => {
    const user = userEvent.setup();
    const onDone = vi.fn();
    wrap(<SponsorBlockDownvoteOffer slug="example-podcast" episodeId="a1b2c3d4e5f6" offer={{ uuid: 'u1', category: 'sponsor' }} onDone={onDone} />);
    expect(mockVote).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Not now' }));
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(mockVote).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Downvote' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith('example-podcast', 'a1b2c3d4e5f6', 'u1', 'down'));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(2));
  });
});

const STATS: SponsorBlockStats = {
  votingEnabled: false, voteBlockReason: 'no_user_id', hasData: true, episodesWithMarks: 4, segmentsUsed: 9, secondsRemoved: 300,
  segmentsByCategory: [{ category: 'sponsor', segments: 9, seconds: 300 }], episodesWaiting: 1, episodesWatching: 2, episodesExhausted: 3,
  submissions: { submitted: 2, duplicate: 1, failed: 1 }, votes: { up: 5, down: 1, failed: 2 },
};

describe('SponsorBlockStatsPanel', () => {
  it('shows counters, the vote failures and why voting is off', () => {
    wrap(<SponsorBlockStatsPanel stats={STATS} />);
    expect(screen.getByText('Segments cut')).not.toBeNull();
    expect(screen.getByText('5 up, 1 down')).not.toBeNull();
    expect(screen.getByText('2 votes could not be sent.')).not.toBeNull();
    expect(screen.getByText(/Save a SponsorBlock user ID/)).not.toBeNull();
    expect(screen.getByText('9 segments, 5m')).not.toBeNull();
  });

  it('shows an empty note when nothing happened', () => {
    wrap(<SponsorBlockStatsPanel stats={{ ...STATS, hasData: false }} />);
    expect(screen.getByText(/nothing to show/)).not.toBeNull();
  });
});
