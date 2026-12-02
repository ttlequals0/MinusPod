import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CommunitySnapshotList from './CommunitySnapshotList';

const mockList = vi.fn();
const mockRestore = vi.fn();

vi.mock('../../api/community', () => ({
  getCommunitySnapshots: (...a: unknown[]) => mockList(...a),
  restoreCommunitySnapshot: (...a: unknown[]) => mockRestore(...a),
}));

const SNAPSHOTS = [
  { id: 7, takenAt: '2026-11-30T03:00:00Z', patternCount: 412, cursor: '31' },
  { id: 6, takenAt: '2026-11-23T03:00:00Z', patternCount: 398, cursor: null },
];

function renderList() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <CommunitySnapshotList />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockList.mockResolvedValue({ snapshots: SNAPSHOTS });
});

describe('CommunitySnapshotList', () => {
  it('renders nothing without snapshots', async () => {
    mockList.mockResolvedValue({ snapshots: [] });
    const { container } = renderList();
    await waitFor(() => expect(mockList).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });

  it('lists snapshots with a Restore button each', async () => {
    renderList();
    expect(await screen.findAllByRole('button', { name: /Restore the snapshot/ })).toHaveLength(2);
    expect(screen.getByText(/412 patterns, manifest 31/)).toBeTruthy();
  });

  it('confirms before restoring and reports the counts', async () => {
    mockRestore.mockResolvedValue({ restored: 10, reinserted: 3, reinsertedNewId: 0, removed: 1, skippedProtected: 2 });
    const user = userEvent.setup();
    renderList();
    await user.click((await screen.findAllByRole('button', { name: /Restore the snapshot/ }))[0]);
    expect(mockRestore).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog').textContent).toContain('Your own and protected patterns are not changed');
    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(mockRestore).toHaveBeenCalledWith(7));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(
      'Restored 10 patterns in place. Added back 3 removed patterns. Removed 1 pattern the sync added. Left 2 protected patterns as they were.'));
  });

  it('names a new-id re-insert and uses singular forms', async () => {
    mockRestore.mockResolvedValue({ restored: 1, reinserted: 1, reinsertedNewId: 1, removed: 1, skippedProtected: 1 });
    const user = userEvent.setup();
    renderList();
    await user.click((await screen.findAllByRole('button', { name: /Restore the snapshot/ }))[0]);
    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(
      'Restored 1 pattern in place. Added back 1 removed pattern (1 under a new id). Removed 1 pattern the sync added. Left 1 protected pattern as it was.'));
  });

  it('cancel closes the dialog without restoring', async () => {
    const user = userEvent.setup();
    renderList();
    await user.click((await screen.findAllByRole('button', { name: /Restore the snapshot/ }))[1]);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(mockRestore).not.toHaveBeenCalled();
  });

  it('shows the error when the restore fails', async () => {
    mockRestore.mockRejectedValue(new Error('boom'));
    const user = userEvent.setup();
    renderList();
    await user.click((await screen.findAllByRole('button', { name: /Restore the snapshot/ }))[0]);
    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(screen.getByRole('status').className).toContain('text-destructive'));
  });
});
