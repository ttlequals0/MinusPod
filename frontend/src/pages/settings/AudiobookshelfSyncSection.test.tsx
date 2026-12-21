import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AudiobookshelfSyncSection, { detailText } from './AudiobookshelfSyncSection';
import type { AudiobookshelfSettings } from '../../api/audiobookshelf';
import { AUDIOBOOKSHELF_DEFAULTS } from '../../api/audiobookshelfDefaults';
import { ApiError } from '../../api/client';
import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';

const mockGet = vi.fn();
const mockUpdate = vi.fn();
const mockTest = vi.fn();
const mockLibraries = vi.fn();
const mockSync = vi.fn();
vi.mock('../../api/audiobookshelf', async (orig) => ({
  ...(await orig<typeof import('../../api/audiobookshelf')>()),
  getAudiobookshelfSettings: (...a: unknown[]) => mockGet(...a),
  updateAudiobookshelfSettings: (...a: unknown[]) => mockUpdate(...a),
  testAudiobookshelfConnection: (...a: unknown[]) => mockTest(...a),
  getAudiobookshelfLibraries: (...a: unknown[]) => mockLibraries(...a),
  syncAudiobookshelfNow: (...a: unknown[]) => mockSync(...a),
}));
const demoFlag = vi.hoisted(() => ({ on: false }));
vi.mock('../../demo/flag', () => ({ get IS_DEMO() { return demoFlag.on; } }));

const defaults = AUDIOBOOKSHELF_DEFAULTS;

const base: AudiobookshelfSettings = {
  ...defaults,
  enabled: true, serverUrl: 'https://abs.example.com', libraryId: 'lib1', folderId: 'fold1',
  apiKeyConfigured: true, feedAuthEnabled: false,
  status: { state: 'idle', blockedReason: null, enabledAt: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, counts: { podcasts: 0, episodes: 0 } },
  defaults,
};

const libraries = { libraries: [
  { id: 'lib1', name: 'Podcasts', folders: [{ id: 'fold1', path: '/podcasts' }] },
  { id: 'lib2', name: 'Shows', folders: [{ id: 'fa', path: '/shows/a' }, { id: 'fb', path: '/shows/b' }] },
] };

function withStatus(status: Partial<AudiobookshelfSettings['status']>, extra: Partial<AudiobookshelfSettings> = {}): AudiobookshelfSettings {
  return { ...base, ...extra, status: { ...base.status, ...status } };
}

function renderSection(data: AudiobookshelfSettings = base) {
  mockGet.mockResolvedValue(data);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AudiobookshelfSyncSection /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  demoFlag.on = false;
  localStorage.setItem('settings-section-audiobookshelf-sync', 'true');
  mockLibraries.mockResolvedValue(libraries);
});

describe('AudiobookshelfSyncSection', () => {
  it('renders the saved values and never echoes the API key', async () => {
    renderSection();
    expect(((await screen.findByLabelText('Server URL')) as HTMLInputElement).value).toBe('https://abs.example.com');
    const key = screen.getByLabelText('API key') as HTMLInputElement;
    expect(key.value).toBe('');
    expect(key.placeholder).toBe('Saved');
    expect(screen.getByText('The key must belong to an Audiobookshelf admin user.')).toBeDefined();
    expect(screen.getByText('Never synced')).toBeDefined();
    expect(screen.getByText(/Older episodes are not sent/)).toBeDefined();
    expect(screen.getByText('Removing a podcast never deletes its files.')).toBeDefined();
  });

  it('saves only the changed fields and sends no API key', async () => {
    mockUpdate.mockResolvedValue({ ...base, maxEpisodesToKeep: 20 });
    renderSection();
    const max = await screen.findByLabelText('Max episodes to keep in Audiobookshelf');
    await userEvent.clear(max);
    await userEvent.type(max, '20');
    await userEvent.tab();
    expect(hasUnsavedChanges()).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ maxEpisodesToKeep: 20 }));
    expect(await screen.findByText('Saved')).toBeDefined();
    expect(hasUnsavedChanges()).toBe(false);
  });

  it('sends the API key only when typed, and an empty string when cleared', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    await userEvent.type(await screen.findByLabelText('API key'), 'abs-token');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenLastCalledWith({ apiKey: 'abs-token' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Clear API key' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenLastCalledWith({ apiKey: '' }));
  });

  it('requires the API key again to change the server', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    const url = await screen.findByLabelText('Server URL');
    const save = () => screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await userEvent.clear(url);
    await userEvent.type(url, 'https://other.example.com');
    expect(screen.getByText('Enter the API key again when changing the server.')).toBeDefined();
    expect(save().disabled).toBe(true);
    await userEvent.type(screen.getByLabelText('API key'), 'k');
    expect(save().disabled).toBe(false);
    await userEvent.click(save());
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ serverUrl: 'https://other.example.com', apiKey: 'k' }));
  });

  it('does not require the key for a trailing slash on the server URL', async () => {
    renderSection();
    await userEvent.type(await screen.findByLabelText('Server URL'), '/');
    expect(screen.queryByText('Enter the API key again when changing the server.')).toBeNull();
  });

  it('shows a save error from the server', async () => {
    mockUpdate.mockRejectedValue(new ApiError('Could not store the API key', 409));
    renderSection();
    await userEvent.type(await screen.findByLabelText('API key'), 'x');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Could not store the API key')).toBeDefined();
  });

  it('warns about plain HTTP from the typed URL', async () => {
    renderSection();
    const url = await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/not encrypted/)).toBeNull();
    await userEvent.clear(url);
    await userEvent.type(url, 'http://192.168.1.5:13378');
    expect(screen.getByText('This connection is not encrypted.')).toBeDefined();
  });

  it('shows the feed key note only when authenticated feeds are on', async () => {
    const { unmount } = renderSection(withStatus({}, { feedAuthEnabled: true }));
    expect(await screen.findByText('Feed URLs in Audiobookshelf include your feed key. Changing the key updates them.')).toBeDefined();
    unmount();
    renderSection();
    await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/include your feed key/)).toBeNull();
  });

  describe('libraries', () => {
    it('lists podcast libraries and hides the folder control for a single folder', async () => {
      renderSection();
      const select = (await screen.findByLabelText('Podcast library')) as HTMLSelectElement;
      expect(select.value).toBe('lib1');
      expect(Array.from(select.options).map((o) => o.text)).toEqual(['Choose a library', 'Podcasts', 'Shows']);
      expect(screen.queryByLabelText('Folder')).toBeNull();
      expect(screen.getByText('Folder: /podcasts')).toBeDefined();
    });

    it('auto-selects the only folder when a library is chosen and saves both ids', async () => {
      mockUpdate.mockResolvedValue(base);
      renderSection(withStatus({}, { libraryId: '', folderId: '' }));
      await userEvent.selectOptions(await screen.findByLabelText('Podcast library'), 'lib1');
      await userEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ libraryId: 'lib1', folderId: 'fold1' }));
    });

    it('enables Save for a sole folder that was never stored without tripping the leave guard', async () => {
      mockUpdate.mockResolvedValue(base);
      renderSection(withStatus({}, { libraryId: 'lib1', folderId: '' }));
      expect(await screen.findByText('Folder: /podcasts')).toBeDefined();
      expect(hasUnsavedChanges()).toBe(false);
      expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(false);
      await userEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ folderId: 'fold1' }));
    });

    it('requires a folder choice when the saved library has several folders', async () => {
      renderSection(withStatus({}, { libraryId: 'lib2', folderId: '' }));
      const folder = (await screen.findByLabelText('Folder')) as HTMLSelectElement;
      expect(folder.value).toBe('');
      expect(hasUnsavedChanges()).toBe(false);
      expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true);
    });

    it('shows a folder select for a library with several folders', async () => {
      mockUpdate.mockResolvedValue(base);
      renderSection();
      await userEvent.selectOptions(await screen.findByLabelText('Podcast library'), 'lib2');
      const folder = screen.getByLabelText('Folder') as HTMLSelectElement;
      expect(folder.value).toBe('');
      await userEvent.selectOptions(folder, 'fb');
      await userEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ libraryId: 'lib2', folderId: 'fb' }));
    });

    it('keeps a saved library that is gone from the server visible', async () => {
      renderSection(withStatus({}, { libraryId: 'old', folderId: 'x' }));
      expect(await screen.findByRole('option', { name: 'old (not found)' })).toBeDefined();
    });

    it('asks to save the connection before loading libraries', async () => {
      renderSection(withStatus({}, { apiKeyConfigured: false }));
      expect(await screen.findByText('Save the server URL and API key first.')).toBeDefined();
      expect(mockLibraries).not.toHaveBeenCalled();
    });

    it('shows the failure and retries on demand', async () => {
      mockLibraries.mockRejectedValueOnce(new ApiError('Could not reach the server', 502));
      renderSection();
      expect(await screen.findByText('Could not reach the server')).toBeDefined();
      await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
      expect(await screen.findByLabelText('Podcast library')).toBeDefined();
    });

    it('shows an empty state with a retry when there are no podcast libraries', async () => {
      mockLibraries.mockResolvedValueOnce({ libraries: [] });
      renderSection();
      expect(await screen.findByText('No podcast libraries found. Create one in Audiobookshelf.')).toBeDefined();
      expect(screen.getByRole('button', { name: 'Retry' })).toBeDefined();
    });
  });

  it('sends the feed kinds and the removal switch', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Local' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'YouTube' }));
    await userEvent.click(screen.getByRole('switch', { name: 'Remove from Audiobookshelf when a feed is deleted' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ syncLocal: true, syncYoutube: false, removeOnDelete: true }));
  });

  it('saves the limit update switch, off by default, and says it overwrites limits', async () => {
    mockUpdate.mockResolvedValue({ ...base, updateMaxEpisodes: true });
    renderSection();
    const toggle = await screen.findByRole('switch', { name: 'Update the limit on existing podcasts' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText(/overwrites limits set in Audiobookshelf/)).toBeDefined();
    await userEvent.click(toggle);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ updateMaxEpisodes: true }));
  });

  it('sends the episode limit switch, which starts off and names what it deletes', async () => {
    mockUpdate.mockResolvedValue({ ...base, enforceEpisodeLimit: true });
    renderSection();
    const toggle = await screen.findByRole('switch', { name: 'Apply the episode limit to synced episodes' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText(/delete the oldest episodes and their files from Audiobookshelf/)).toBeDefined();
    expect(screen.getByText(/The limit counts only episodes MinusPod sent. Other episodes are left alone and are not counted./)).toBeDefined();
    await userEvent.click(toggle);
    expect(hasUnsavedChanges()).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ enforceEpisodeLimit: true }));
  });

  it.each([
    ['not_configured', 'Enter the server URL and API key and choose a library.'],
    ['invalid_server_url', 'The server URL is not valid.'],
    ['base_url_unset', 'Set BASE_URL to the public address of this server.'],
    ['token_unreadable', 'The saved API key cannot be read. Enter it again.'],
  ] as const)('shows the blocked notice for %s', async (blockedReason, text) => {
    renderSection(withStatus({ state: 'blocked', blockedReason }));
    expect(await screen.findByText(text)).toBeDefined();
  });

  it('shows no blocked notice while idle', async () => {
    renderSection();
    await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/Set BASE_URL/)).toBeNull();
  });

  it('shows the last sync summary', async () => {
    const recent = new Date(Date.now() - 5 * 60_000).toISOString();
    renderSection(withStatus({ lastSuccessAt: recent, counts: { podcasts: 3, episodes: 12 } }));
    expect(await screen.findByText('Last sync 5m ago: 3 podcasts, 12 episodes')).toBeDefined();
  });

  it('shows plain text for each last error and strips the feed suffix', async () => {
    renderSection(withStatus({ state: 'error', lastError: 'token_refused' }));
    expect(await screen.findByText('Audiobookshelf refused the API key.')).toBeDefined();
    expect(detailText('server_unreachable:example-podcast')).toBe('Could not reach the server. Retrying.');
    expect(detailText('trim_failed:example-podcast')).toBe('Could not apply the episode limit to a podcast. Retrying.');
    expect(detailText('trim_refused:example-podcast')).toMatch(/delete permission/);
    expect(detailText('library_missing')).toBe('The library no longer exists. Choose another.');
    expect(detailText('something_else')).toBe('something_else');
  });

  it.each([
    [{ ran: true, ok: true, detail: 'ok', created: 2, pushed: 5, updated: 1, removed: 0 }, 'Synced: 2 podcasts added, 5 episodes sent, 1 podcast updated.'],
    [{ ran: true, ok: true, detail: 'ok', created: 0, pushed: 0, updated: 0, removed: 3 }, 'Synced: 3 podcasts removed.'],
    [{ ran: true, ok: true, detail: 'ok', created: 0, pushed: 0, updated: 0, removed: 0, trimmed: 2 }, 'Synced: 2 old episodes deleted.'],
    [{ ran: true, ok: true, detail: 'ok', created: 0, pushed: 0, updated: 0, removed: 0 }, 'Nothing to sync.'],
    [{ ran: false, ok: false, detail: 'disabled', created: 0, pushed: 0, updated: 0, removed: 0 }, 'Audiobookshelf sync is off.'],
    [{ ran: false, ok: false, detail: 'base_url_unset', created: 0, pushed: 0, updated: 0, removed: 0 }, 'Set BASE_URL to the public address of this server.'],
    [{ ran: true, ok: false, detail: 'token_refused', created: 0, pushed: 0, updated: 0, removed: 0 }, 'Audiobookshelf refused the API key.'],
    [{ ran: true, ok: false, detail: 'server_unreachable:example-podcast', created: 1, pushed: 0, updated: 0, removed: 0 }, 'Could not reach the server. Retrying.'],
  ])('runs Sync now and shows a sentence for %#', async (result, text) => {
    mockSync.mockResolvedValue(result);
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText(text)).toBeDefined();
  });

  it('shows a run that did not happen as a notice, a failed run as an alert and a finished run as success', async () => {
    mockSync.mockResolvedValueOnce({ ran: false, ok: false, detail: 'disabled', created: 0, pushed: 0, updated: 0, removed: 0 });
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    const notice = await screen.findByText('Audiobookshelf sync is off.');
    expect(notice.getAttribute('role')).toBe('status');
    expect(notice.className).toContain('text-warning');
    mockSync.mockResolvedValueOnce({ ran: true, ok: false, detail: 'token_refused', created: 0, pushed: 0, updated: 0, removed: 0 });
    await userEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    expect((await screen.findByText('Audiobookshelf refused the API key.')).getAttribute('role')).toBe('alert');
    mockSync.mockResolvedValueOnce({ ran: true, ok: true, detail: 'ok', created: 1, pushed: 0, updated: 0, removed: 0 });
    await userEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    expect((await screen.findByText('Synced: 1 podcast added.')).className).toContain('text-success');
  });

  it('shows the already-running message on a 409', async () => {
    mockSync.mockRejectedValue(new ApiError('busy', 409));
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText('A sync is already running.')).toBeDefined();
  });

  it('disables Sync now and Test connection while there are unsaved changes', async () => {
    renderSection();
    const url = await screen.findByLabelText('Server URL');
    expect((screen.getByRole('button', { name: 'Test connection' }) as HTMLButtonElement).disabled).toBe(false);
    await userEvent.type(url, '/x');
    expect((screen.getByRole('button', { name: 'Sync now' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Test connection' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('disables Sync now while blocked', async () => {
    renderSection(withStatus({ state: 'blocked', blockedReason: 'base_url_unset' }));
    expect(((await screen.findByRole('button', { name: 'Sync now' })) as HTMLButtonElement).disabled).toBe(true);
  });

  it('tests the saved connection', async () => {
    mockTest.mockResolvedValue({ ok: true, reachable: true, detail: 'Connected. The server accepted the API token.' });
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText('Connected. The server accepted the API token.')).toBeDefined();
  });

  it('shows a load failure with Retry instead of an empty form', async () => {
    mockGet.mockRejectedValue(new ApiError('boom', 500));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><AudiobookshelfSyncSection /></QueryClientProvider>);
    expect(await screen.findByText('Could not load Audiobookshelf sync settings.')).toBeDefined();
    expect(screen.queryByLabelText('Server URL')).toBeNull();
  });

  it('disables saving and syncing in the demo', async () => {
    demoFlag.on = true;
    renderSection();
    await screen.findByLabelText('Server URL');
    expect((screen.getByRole('button', { name: 'Sync now' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Test connection' })).toBeNull();
  });
});
