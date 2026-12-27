import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import DataManagementSection from './DataManagementSection';
import { rememberSaved, savedHere } from '../../hooks/useListeningProgress';

const mockDownloadBackup = vi.fn();
const mockExportOpml = vi.fn();
const mockGetCulvert = vi.fn();
const mockClearListening = vi.fn();

vi.mock('../../api/settings', () => ({
  getSystemStatus: () => Promise.resolve({ settings: {} }),
  downloadBackup: (...args: unknown[]) => mockDownloadBackup(...args),
  exportOpml: (...args: unknown[]) => mockExportOpml(...args),
}));

vi.mock('../../api/listening', () => ({
  clearListening: (...args: unknown[]) => mockClearListening(...args),
}));

vi.mock('../../api/culvert', async (orig) => ({
  ...(await orig<typeof import('../../api/culvert')>()),
  getCulvertSettings: (...args: unknown[]) => mockGetCulvert(...args),
}));

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DataManagementSection
          onResetEpisodes={() => {}}
          resetIsPending={false}
          resetData={undefined}
          maxRssBytes={200 * 1024 * 1024}
          onMaxRssBytesChange={() => {}}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('DataManagementSection backup export', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.setItem('settings-section-data-management', 'true');
    mockDownloadBackup.mockResolvedValue(undefined);
    mockGetCulvert.mockResolvedValue({ enabled: false, active: false, status: { state: 'disabled', rotation: null } });
    mockExportOpml.mockResolvedValue(undefined);
  });

  it('requests encryption from the primary backup action', async () => {
    renderSection();

    await userEvent.click(screen.getByRole('button', { name: 'Download encrypted backup' }));

    await waitFor(() => expect(mockDownloadBackup).toHaveBeenCalledWith(true));
  });

  it('requires confirmation before requesting a plaintext backup', async () => {
    renderSection();
    const button = screen.getByRole('button', { name: 'Download plaintext database backup' });

    await userEvent.click(button);
    expect(mockDownloadBackup).not.toHaveBeenCalled();
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Download plaintext' }));

    await waitFor(() => expect(mockDownloadBackup).toHaveBeenCalledWith(false));
  });

  it('explains how to recover when encrypted export is unavailable', async () => {
    mockDownloadBackup.mockRejectedValue(new Error('backup_encryption_unavailable'));
    renderSection();

    await userEvent.click(screen.getByRole('button', { name: 'Download encrypted backup' }));

    expect(await screen.findByText(
      'Encrypted backup unavailable. Set MINUSPOD_MASTER_PASSPHRASE and restart, or download plaintext below.',
    )).toBeDefined();
  });

  it('uses Mac-aware copy when encrypted export is unavailable in the Mac app', async () => {
    mockDownloadBackup.mockRejectedValue(new Error('backup_encryption_unavailable'));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <DataManagementSection
            onResetEpisodes={() => {}}
            resetIsPending={false}
            resetData={undefined}
            maxRssBytes={200 * 1024 * 1024}
            onMaxRssBytesChange={() => {}}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole('button', { name: 'Download encrypted backup' }));

    expect(await screen.findByText(
      'Encrypted backup unavailable. Restart MinusPod to set up encryption, or download plaintext below.',
    )).toBeDefined();
  });
});

describe('DataManagementSection OPML address', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.setItem('settings-section-data-management', 'true');
    mockExportOpml.mockResolvedValue(undefined);
  });

  it('shows no address option while Culvert is not active', async () => {
    mockGetCulvert.mockResolvedValue({ enabled: false, active: false, status: { state: 'disabled', rotation: null } });
    renderSection();
    await waitFor(() => expect(mockGetCulvert).toHaveBeenCalled());
    expect(screen.queryByLabelText('Modified feeds use')).toBeNull();
  });

  it('downloads the modified OPML with remote addresses when chosen', async () => {
    mockGetCulvert.mockResolvedValue({ enabled: true, active: true, status: { state: 'connected', rotation: null } });
    renderSection();
    await userEvent.selectOptions(await screen.findByLabelText('Modified feeds use'), 'remote');
    await userEvent.click(screen.getByRole('button', { name: 'Modified feeds' }));
    await waitFor(() => expect(mockExportOpml).toHaveBeenCalledWith('modified', undefined, 'remote'));
  });

  it('keeps the original export on upstream addresses', async () => {
    mockGetCulvert.mockResolvedValue({ enabled: true, active: true, status: { state: 'connected', rotation: null } });
    renderSection();
    await userEvent.selectOptions(await screen.findByLabelText('Modified feeds use'), 'remote');
    await userEvent.click(screen.getByRole('button', { name: 'Original feeds' }));
    await waitFor(() => expect(mockExportOpml).toHaveBeenCalledWith('original', undefined, 'local'));
  });
});

describe('DataManagementSection listening progress reset', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.setItem('settings-section-data-management', 'true');
    mockGetCulvert.mockResolvedValue({ enabled: false, active: false, status: { state: 'disabled', rotation: null } });
    mockClearListening.mockResolvedValue({ cleared: 4 });
  });

  it('confirms before clearing listening progress and reports the cleared count', async () => {
    rememberSaved('example-podcast/ep-1', { positionSeconds: 42, durationSeconds: 300, played: false, changedAt: 10 });
    renderSection();
    await userEvent.click(screen.getByRole('button', { name: 'Clear listening progress' }));
    expect(mockClearListening).not.toHaveBeenCalled();
    const dialog = screen.getByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Clear listening progress' }));
    await waitFor(() => expect(mockClearListening).toHaveBeenCalledOnce());
    expect(savedHere.size).toBe(0);
    expect((await screen.findByRole('status')).textContent).toContain('Cleared 4 listening entries.');
  });
});
