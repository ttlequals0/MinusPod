/** AdSieveVoteButtons and AdSieveStateBadges: vote states, undo, the downvote reason and the disabled explanation. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AdSieveVoteButtons, { VOTING_OFF_TITLE } from './AdSieveVoteButtons';
import { AdSieveStateBadges } from './AdSieveStateBadges';
import type { AdPattern } from '../api/patterns';

const mockVote = vi.fn();
const mockSync = vi.fn();

vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  getCommunitySyncStatus: (...a: unknown[]) => mockSync(...a),
}));
vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  voteOnPattern: (...a: unknown[]) => mockVote(...a),
}));

const pattern = (over: Partial<AdPattern> = {}) => ({
  id: 7, source: 'community', community_id: 'a1b2c3d4-0000-4000-8000-000000000001', sponsor: 'Acme',
  community_vote: null, ...over,
}) as AdPattern;

function renderButtons(p: AdPattern, variant: 'card' | 'table' | 'dialog' = 'card') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><AdSieveVoteButtons pattern={p} variant={variant} /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mockSync.mockResolvedValue({ consent: 'contribute' });
  mockVote.mockResolvedValue(pattern());
});

describe('AdSieveVoteButtons', () => {
  it.each([['local'], ['imported']])('renders nothing on a %s pattern', (source) => {
    const { container } = renderButtons(pattern({ source: source as AdPattern['source'], community_id: null }));
    expect(container.firstChild).toBeNull();
  });

  it('shows no vote as two unpressed buttons', async () => {
    renderButtons(pattern());
    const up = await screen.findByRole('button', { name: 'Upvote Acme' });
    expect(up.getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByRole('button', { name: 'Downvote Acme' }).getAttribute('aria-pressed')).toBe('false');
  });

  it.each([['up', 'Upvote Acme'], ['down', 'Downvote Acme']] as const)('marks an existing %s vote as pressed', async (vote, name) => {
    renderButtons(pattern({ community_vote: vote }));
    expect((await screen.findByRole('button', { name })).getAttribute('aria-pressed')).toBe('true');
  });

  it('sends an upvote, and undo when the pressed button is pressed again', async () => {
    const user = userEvent.setup();
    const { unmount } = renderButtons(pattern());
    await waitFor(() => expect((screen.getByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole('button', { name: 'Upvote Acme' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith(7, 'up', undefined));
    unmount();
    renderButtons(pattern({ community_vote: 'up' }));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole('button', { name: 'Upvote Acme' }));
    await waitFor(() => expect(mockVote).toHaveBeenLastCalledWith(7, 'undo', undefined));
  });

  it('asks for a reason before a downvote, warns it turns the pattern off, and sends nothing until confirmed', async () => {
    const user = userEvent.setup();
    renderButtons(pattern());
    await waitFor(() => expect((screen.getByRole('button', { name: 'Downvote Acme' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole('button', { name: 'Downvote Acme' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/turns the pattern off on this instance/)).toBeDefined();
    expect(mockVote).not.toHaveBeenCalled();
    const reasons = within(dialog).getAllByRole('option').map((o) => (o as HTMLOptionElement).value);
    expect(reasons).toEqual(['false_positive', 'wrong_sponsor', 'not_an_ad', 'contaminated_text', 'other']);
    await user.selectOptions(within(dialog).getByLabelText('Reason'), 'not_an_ad');
    await user.click(within(dialog).getByRole('button', { name: 'Downvote' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith(7, 'down', 'not_an_ad'));
  });

  it('cancelling the reason dialog sends nothing', async () => {
    const user = userEvent.setup();
    renderButtons(pattern());
    await waitFor(() => expect((screen.getByRole('button', { name: 'Downvote Acme' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole('button', { name: 'Downvote Acme' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }));
    expect(mockVote).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each([['receive'], ['neither'], [null]])('disables both buttons with the reason when consent is %s', async (consent) => {
    mockSync.mockResolvedValue({ consent });
    renderButtons(pattern());
    const up = await screen.findByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement;
    expect(up.disabled).toBe(true);
    await waitFor(() => expect(up.title).toBe(VOTING_OFF_TITLE));
    expect((screen.getByRole('button', { name: 'Downvote Acme' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('says the settings are being checked while the status loads', async () => {
    mockSync.mockReturnValue(new Promise(() => undefined));
    renderButtons(pattern());
    const up = await screen.findByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement;
    expect(up.disabled).toBe(true);
    expect(up.title).toBe('Checking AdSieve settings');
  });

  it('says the settings could not be checked when the status fails', async () => {
    mockSync.mockRejectedValue(new Error('down'));
    renderButtons(pattern());
    await waitFor(() => expect((screen.getByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement).title)
      .toBe('Could not check AdSieve settings.'));
    expect((screen.getByRole('button', { name: 'Downvote Acme' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the explanation in the dialog variant and labels the buttons', async () => {
    mockSync.mockResolvedValue({ consent: 'receive' });
    renderButtons(pattern(), 'dialog');
    expect(await screen.findByText(VOTING_OFF_TITLE, { selector: 'p' })).toBeDefined();
    expect(screen.getByRole('button', { name: 'Upvote' })).toBeDefined();
  });

  it('shows a failed vote beside the buttons', async () => {
    mockVote.mockRejectedValue(new Error('Voting needs Receive and contribute in Settings'));
    const user = userEvent.setup();
    renderButtons(pattern());
    await waitFor(() => expect((screen.getByRole('button', { name: 'Upvote Acme' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole('button', { name: 'Upvote Acme' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/Voting needs/);
  });
});

describe('AdSieveStateBadges', () => {
  const badges = (over: Partial<AdPattern>) => render(<AdSieveStateBadges pattern={pattern(over)} />);

  it('renders nothing for an AdSieve pattern with no state', () => {
    expect(badges({ adsieveEditState: 'unedited' }).container.firstChild).toBeNull();
  });

  it('names why AdSieve removed a pattern, the edit and the variant', () => {
    badges({ community_removal_reason: 'strikes', adsieveEditState: 'edited', community_variant_id: 'x' });
    expect(screen.getByText('Removed from AdSieve: too many downvotes')).toBeDefined();
    expect(screen.getByText('Edited')).toBeDefined();
    expect(screen.getByText('Submitted as a variant')).toBeDefined();
  });

  it('marks an own pattern that was shared', () => {
    badges({ source: 'local', community_id: null, community_submit_result: 'created' });
    expect(screen.getByText('Submitted')).toBeDefined();
  });

  it('marks an own pattern sent as a variant and one AdSieve already had', () => {
    badges({ source: 'local', community_id: null, community_submit_result: 'variant' });
    expect(screen.getByText('Submitted as a variant')).toBeDefined();
  });

  it('counts a confirmed duplicate as submitted', () => {
    badges({ source: 'local', community_id: null, community_submit_result: 'confirmed_existing' });
    expect(screen.getByText('Submitted')).toBeDefined();
  });

  it('shows a rejection without the submitted badge', () => {
    badges({ source: 'local', community_id: null, community_submit_result: 'rejected' });
    expect(screen.getByText('Rejected by AdSieve')).toBeDefined();
    expect(screen.queryByText('Submitted')).toBeNull();
  });
});
