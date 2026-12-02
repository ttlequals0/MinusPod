import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import CleanupTab from './CleanupTab';
import { ApiError } from '../../api/client';
import type { SponsorCleanupSuggestion } from '../../api/patternCleanup';

const mockSettings = vi.fn();
vi.mock('../../api/settings', () => ({ getSettings: (...a: unknown[]) => mockSettings(...a) }));

const mockPatternList = vi.fn();
const mockList = vi.fn();
const mockApprove = vi.fn();
const mockReject = vi.fn();
const mockUndo = vi.fn();

vi.mock('../../api/patternCleanup', () => ({
  patternCleanupQueryKey: ['patternCleanup'],
  getPatternCleanupSuggestions: (...a: unknown[]) => mockPatternList(...a),
  approveCleanupSuggestion: vi.fn(),
  rejectCleanupSuggestion: vi.fn(),
  undoCleanupSuggestion: vi.fn(),
  bulkCleanupSuggestions: vi.fn(),
  getSponsorCleanupSuggestions: (...a: unknown[]) => mockList(...a),
  approveSponsorCleanupSuggestion: (...a: unknown[]) => mockApprove(...a),
  rejectSponsorCleanupSuggestion: (...a: unknown[]) => mockReject(...a),
  undoSponsorCleanupSuggestion: (...a: unknown[]) => mockUndo(...a),
}));

const state = (id: number, name: string) => ({
  id, name, aliases: [], tags: [], isActive: true, origin: null,
});

function suggestion(
  id: number,
  kind: SponsorCleanupSuggestion['kind'],
  payload: SponsorCleanupSuggestion['payload'],
  overrides: Partial<SponsorCleanupSuggestion> = {},
): SponsorCleanupSuggestion {
  return {
    id, runId: 1, sponsorId: 10 + id, kind, status: 'pending', confidence: 0.9,
    reasons: [`reason for ${kind}`], payload,
    before: { sponsor: state(10 + id, 'Akme Holdings') },
    applied: null, createdAt: '2026-10-05T04:00:00Z', reviewedAt: null,
    sponsor: { id: 10 + id, name: 'Akme Holdings', isActive: true, patternCount: 3 },
    ...overrides,
  };
}

const RENAME = suggestion(1, 'sponsor_rename', { name: 'Acme Holdings' });
const MERGE = suggestion(2, 'sponsor_merge', { intoId: 99, into: 'Acme Corp' });
const NOT_SPONSOR = suggestion(3, 'sponsor_not_sponsor', {}, {
  before: { sponsor: state(13, 'Security Hour') },
  sponsor: { id: 13, name: 'Security Hour', isActive: true, patternCount: 1 },
});
const ALL = [RENAME, MERGE, NOT_SPONSOR];

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <CleanupTab />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const card = (id: number) => screen.getByTestId(`sponsor-suggestion-${id}`);

beforeEach(() => {
  vi.clearAllMocks();
  mockSettings.mockResolvedValue({ llmEnabled: true });
  mockPatternList.mockResolvedValue([]);
  mockList.mockResolvedValue(ALL);
  mockApprove.mockImplementation(async (id: number) => ({ ...RENAME, id, status: 'approved' }));
  mockReject.mockImplementation(async (id: number) => ({ ...RENAME, id, status: 'rejected' }));
  mockUndo.mockImplementation(async (id: number) => ({ ...RENAME, id, status: 'undone' }));
});

describe('Sponsor name suggestions', () => {
  it('lists one suggestion of each kind with the consequence stated before approval', async () => {
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    expect(screen.getByRole('heading', { name: 'Sponsor names' })).toBeDefined();

    expect(within(card(1)).getByText('Rename sponsor')).toBeDefined();
    expect(within(card(1)).getByText('Akme Holdings', { selector: 'span.line-through' })).toBeDefined();
    expect(within(card(1)).getByText('Acme Holdings')).toBeDefined();
    expect(within(card(1)).getByText('Approving renames the sponsor. The old name stays as an alias.')).toBeDefined();

    expect(within(card(2)).getByText('Merge sponsors')).toBeDefined();
    expect(within(card(2)).getByText('Keep').nextElementSibling?.textContent).toContain('Acme Corp');
    expect(within(card(2)).getByText('Retire').nextElementSibling?.textContent).toContain('Akme Holdings');
    expect(within(card(2)).getByText(
      'Merges Akme Holdings into Acme Corp. Akme Holdings stays as an alias. Moves 3 patterns to Acme Corp.',
    )).toBeDefined();

    expect(within(card(3)).getByText('Not a sponsor')).toBeDefined();
    expect(within(card(3)).getByText(
      'Approving stops using "Security Hour" as a sponsor name. Its 1 pattern stays as it is.',
    )).toBeDefined();
    expect(within(card(1)).getByText('90% confidence')).toBeDefined();
    expect(within(card(1)).getByText('reason for sponsor_rename')).toBeDefined();
  });

  it('approves and rejects one suggestion and refetches', async () => {
    const user = userEvent.setup();
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    await user.click(within(card(1)).getByRole('button', { name: /^Approve / }));
    await waitFor(() => expect(mockApprove).toHaveBeenCalledWith(1));
    await waitFor(() => expect(mockList.mock.calls.length).toBeGreaterThan(1));
    await user.click(within(card(2)).getByRole('button', { name: /^Reject / }));
    await waitFor(() => expect(mockReject).toHaveBeenCalledWith(2));
  });

  it('offers Undo on an approved merge and says what moved', async () => {
    const user = userEvent.setup();
    mockList.mockResolvedValue([{
      ...MERGE, status: 'approved', reviewedAt: '2026-10-06T04:00:00Z',
      applied: { movedPatternIds: [4, 5] },
    }]);
    renderTab();
    await screen.findByTestId('sponsor-suggestion-2');
    expect(within(card(2)).queryByRole('button', { name: /^Approve / })).toBeNull();
    expect(within(card(2)).getByText('Moved 2 patterns to Acme Corp. Akme Holdings is retired and kept there as an alias.')).toBeDefined();
    await user.click(within(card(2)).getByRole('button', { name: /^Undo / }));
    await waitFor(() => expect(mockUndo).toHaveBeenCalledWith(2));
  });

  it('names each action after its sponsor', async () => {
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    expect(within(card(1)).getByRole('button', { name: 'Approve Akme Holdings' })).toBeDefined();
    expect(within(card(1)).getByRole('button', { name: 'Reject Akme Holdings' })).toBeDefined();
    expect(within(card(3)).getByRole('button', { name: 'Approve Security Hour' })).toBeDefined();
  });

  it('states the tags a merge gives the kept sponsor and says nothing when there are none', async () => {
    mockList.mockResolvedValue([
      suggestion(2, 'sponsor_merge', { intoId: 99, into: 'Acme Corp', gainedTags: ['finance', 'tech'] }),
      suggestion(4, 'sponsor_merge', { intoId: 99, into: 'Acme Corp', gainedTags: [] }),
    ]);
    renderTab();
    await screen.findByTestId('sponsor-suggestion-2');
    expect(within(card(2)).getByText('Acme Corp also gains the tags: finance, tech.')).toBeDefined();
    expect(within(card(4)).queryByText(/also gains/)).toBeNull();
  });

  it('moves focus to the next card heading after an action removes a card, then to the section heading', async () => {
    const user = userEvent.setup();
    let remaining = [RENAME, MERGE];
    mockList.mockImplementation(async () => remaining);
    mockApprove.mockImplementation(async (id: number) => {
      remaining = remaining.filter((s) => s.id !== id);
      return { ...RENAME, id, status: 'approved' };
    });
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    await user.click(within(card(1)).getByRole('button', { name: /^Approve / }));
    await waitFor(() => expect(screen.queryByTestId('sponsor-suggestion-1')).toBeNull());
    await waitFor(() => expect(document.activeElement?.id).toBe('sponsor-suggestion-2-heading'));
    await user.click(within(card(2)).getByRole('button', { name: /^Approve / }));
    await waitFor(() => expect(screen.queryByTestId('sponsor-suggestion-2')).toBeNull());
    await waitFor(() => expect(document.activeElement?.id).toBe('sponsor-suggestions-heading'));
  });

  it('shows rejected suggestions without actions', async () => {
    mockList.mockResolvedValue([{ ...RENAME, status: 'rejected' }]);
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    expect(within(card(1)).getByText(/Rejected/)).toBeDefined();
    expect(within(card(1)).queryByRole('button')).toBeNull();
  });

  it.each(['rejected', 'undone'] as const)('describes %s suggestions without claiming they are applied', async (status) => {
    mockList.mockResolvedValue(ALL.map((s) => ({ ...s, status })));
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    const message = status === 'rejected'
      ? 'Suggestion rejected. No changes were applied.'
      : 'Changes from this suggestion were undone.';
    for (const s of ALL) {
      expect(within(card(s.id)).getByText(message)).toBeDefined();
      expect(within(card(s.id)).queryByRole('button')).toBeNull();
      expect(within(card(s.id)).queryByText(/Moved|is retired|no longer used|also gains/)).toBeNull();
    }
  });

  it('explains a stale suggestion and refetches so the row drops', async () => {
    const user = userEvent.setup();
    mockApprove.mockRejectedValue(new ApiError('stale_suggestion', 409));
    renderTab();
    await screen.findByTestId('sponsor-suggestion-2');
    const before = mockList.mock.calls.length;
    await user.click(within(card(2)).getByRole('button', { name: /^Approve / }));
    expect((await screen.findByRole('alert')).textContent).toContain(
      'This suggestion is out of date and was removed.',
    );
    await waitFor(() => expect(mockList.mock.calls.length).toBeGreaterThan(before));
  });

  it('explains a refused undo and an already handled suggestion', async () => {
    const user = userEvent.setup();
    mockList.mockResolvedValue([{ ...RENAME, status: 'approved' }, MERGE]);
    mockUndo.mockRejectedValue(new ApiError('invalid_transition', 409));
    mockApprove.mockRejectedValue(new ApiError('invalid_transition', 409));
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    await user.click(within(card(1)).getByRole('button', { name: /^Undo / }));
    expect((await screen.findByRole('alert')).textContent).toContain('Cannot undo: the sponsor or its patterns changed after the approval.');
    await user.click(within(card(2)).getByRole('button', { name: /^Approve / }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('already handled'));
  });

  it('shows the reason the server gives when an undo is refused', async () => {
    const user = userEvent.setup();
    mockList.mockResolvedValue([{ ...RENAME, status: 'approved' }]);
    mockUndo.mockRejectedValue(new ApiError('invalid_transition', 409, { error: 'invalid_transition', details: 'another sponsor now uses the name' }));
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    await user.click(within(card(1)).getByRole('button', { name: /^Undo / }));
    expect((await screen.findByRole('alert')).textContent).toContain('Undo is unavailable: another sponsor now uses the name.');
  });

  it('keeps pattern suggestions in view beside the sponsor list', async () => {
    mockPatternList.mockResolvedValue([{
      id: 50, runId: 1, patternId: 7, kind: 'category', status: 'pending', confidence: 0.8, reasons: [],
      payload: { category: 'cross_promo' }, before: null, applied: null, createdAt: '2026-10-05T04:00:00Z',
      reviewedAt: null,
      pattern: { id: 7, sponsor: 'Acme', scope: 'global', networkId: null, podcastTitle: null, isActive: true,
        confirmationCount: 1, falsePositiveCount: 0, lastMatchedAt: null, createdAt: null },
    }]);
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    await screen.findByTestId('cleanup-suggestion-50');
    expect(screen.getByRole('heading', { name: 'Pattern suggestions' })).toBeDefined();
  });

  it('filters by a sponsor kind and skips the pattern list', async () => {
    const user = userEvent.setup();
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    mockPatternList.mockClear();
    await user.selectOptions(screen.getByLabelText('Kind'), 'sponsor_merge');
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'sponsor_merge' })));
    expect(mockPatternList).not.toHaveBeenCalled();
  });

  it('queries only the pattern list for a pattern kind', async () => {
    const user = userEvent.setup();
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    mockList.mockClear();
    await user.selectOptions(screen.getByLabelText('Kind'), 'trim');
    await waitFor(() => expect(mockPatternList).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'trim' })));
    expect(mockList).not.toHaveBeenCalled();
  });

  it('shows the shared empty state when neither list has rows', async () => {
    mockList.mockResolvedValue([]);
    renderTab();
    expect(await screen.findByText(/No suggestions yet/)).toBeDefined();
    expect(screen.queryByRole('heading', { name: 'Sponsor names' })).toBeNull();
  });

  it('shows the filtered empty state for a sponsor kind', async () => {
    const user = userEvent.setup();
    renderTab();
    await screen.findByTestId('sponsor-suggestion-1');
    mockList.mockResolvedValue([]);
    await user.selectOptions(screen.getByLabelText('Kind'), 'sponsor_rename');
    expect(await screen.findByText('No suggestions match these filters.')).toBeDefined();
  });

  it('shows the load error when the sponsor list fails', async () => {
    mockList.mockRejectedValue(new ApiError('boom', 500));
    renderTab();
    expect(await screen.findByText('Could not load suggestions.')).toBeDefined();
  });

  it('shows a skeleton while the sponsor list loads', async () => {
    mockList.mockReturnValue(new Promise(() => {}));
    renderTab();
    expect(await screen.findByTestId('skeleton-rows')).toBeDefined();
  });
});
