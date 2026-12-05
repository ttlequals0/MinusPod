/** AdSieveDownvoteOffer: nothing is sent unless Downvote is pressed. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AdSieveDownvoteOffer from './AdSieveDownvoteOffer';

const mockVote = vi.fn();

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  voteOnPattern: (...a: unknown[]) => mockVote(...a),
}));

const offer = { patternId: 7, communityId: 'a1b2c3d4-0000-4000-8000-000000000001', sponsor: 'Acme' };

function renderOffer(onDone = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AdSieveDownvoteOffer offer={offer} onDone={onDone} /></QueryClientProvider>);
  return onDone;
}

beforeEach(() => {
  vi.clearAllMocks();
  mockVote.mockResolvedValue({});
});

describe('AdSieveDownvoteOffer', () => {
  it('asks, naming the sponsor, and warns the pattern turns off', () => {
    renderOffer();
    expect(screen.getByText('This match came from an AdSieve pattern for Acme. Downvote it?')).toBeDefined();
    expect(screen.getByText(/turns the pattern off on this instance/)).toBeDefined();
    expect(mockVote).not.toHaveBeenCalled();
  });

  it('Not now sends nothing and closes', async () => {
    const onDone = renderOffer();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Not now' }));
    expect(mockVote).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('Downvote sends one false positive vote and closes', async () => {
    const onDone = renderOffer();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Downvote' }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(mockVote).toHaveBeenCalledTimes(1);
    expect(mockVote).toHaveBeenCalledWith(7, 'down', 'false_positive');
  });

  it('stays open and says why when the vote fails', async () => {
    mockVote.mockRejectedValue(new Error('Voting needs Receive and contribute in Settings'));
    const onDone = renderOffer();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Downvote' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/Voting needs/);
    expect(onDone).not.toHaveBeenCalled();
  });
});
