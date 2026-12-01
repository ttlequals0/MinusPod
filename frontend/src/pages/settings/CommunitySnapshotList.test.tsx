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
    expect(screen.getByRole('dialog').textContent).toContain('Your own patterns, protected patterns');
    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(mockRestore).toHaveBeenCalledWith(7));
    expect((await screen.findByRole('status')).textContent).toContain('Restored 10 patterns, added back 3, removed 1, left 2 protected');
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
    expect((await screen.findByRole('status')).className).toContain('text-destructive');
  });
});
