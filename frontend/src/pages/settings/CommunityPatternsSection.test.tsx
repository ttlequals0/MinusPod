/** CommunityPatternsSection.tsx: consent, schedule, Sync now, categories, identity, matching switch and purge. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CommunityPatternsSection from './CommunityPatternsSection';
import { ApiError } from '../../api/client';
import { COMMUNITY_SYNC_STATUS_KEY, type CommunitySyncStatus } from '../../api/community';

const mockGet = vi.fn();
const mockUpdate = vi.fn();
const mockPurge = vi.fn();
const mockSync = vi.fn();
const mockReveal = vi.fn();
const mockSystem = vi.fn();

vi.mock('../../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/community')>()),
  getCommunitySyncSettings: (...args: unknown[]) => mockGet(...args),
  getCommunitySyncStatus: (...args: unknown[]) => mockGet(...args),
  startCommunitySync: (...args: unknown[]) => mockSync(...args),
  getCommunityInstanceId: (...args: unknown[]) => mockReveal(...args),
  updateCommunitySyncSettings: (...args: unknown[]) => mockUpdate(...args),
  purgeAllCommunityPatterns: (...args: unknown[]) => mockPurge(...args),
  getCommunitySnapshots: () => Promise.resolve({ snapshots: [] }),
  restoreCommunitySnapshot: vi.fn(),
}));

vi.mock('../../api/settings', () => ({
  getSystemStatus: (...args: unknown[]) => mockSystem(...args),
}));

function makeSettings(overrides: Partial<CommunitySyncStatus> = {}): CommunitySyncStatus {
  return {
    running: false,
    consent: null,
    consentPromptMoved: false,
    enabled: false,
    serverUrl: 'https://pattern.example.com',
    frequency: 'daily',
    nextSyncAt: null,
    lastRun: null,
    lastSuccessAt: null,
    lastChanged: null,
    lastError: null,
    lastSummary: null,
    cursor: 0,
    categories: [],
    categoryBreakdown: {},
    instanceIdSet: false,
    publicSubmitterId: null,
    cryptoReady: true,
    serverContract: null,
    writesPaused: null,
    communityPatternsMatchingEnabled: true,
    communitySnapshotsKeep: 3,
    ...overrides,
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: 0 },
      mutations: { retry: false },
    },
  });
}

function renderSection() {
  return render(
    <QueryClientProvider client={makeClient()}>
      <CommunityPatternsSection />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockResolvedValue(makeSettings());
  mockUpdate.mockResolvedValue(makeSettings());
  mockSystem.mockResolvedValue({ patternServer: null });
});

describe('CommunityPatternsSection consent', () => {
  it('shows no choice selected and no sync controls before an answer', async () => {
    renderSection();
    await screen.findByRole('radiogroup', { name: 'AdSieve sharing' });
    await waitFor(() => expect(mockSystem).toHaveBeenCalled());
    for (const call of mockSystem.mock.calls) expect(call).toEqual([]);
    for (const radio of screen.getAllByRole('radio')) expect((radio as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/Nothing is sent to AdSieve until you choose/)).toBeDefined();
    expect((screen.getByRole('button', { name: 'Sync now' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText('What to sync')).toBeNull();
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it('says why submitting and voting are paused and that patterns still sync', async () => {
    mockGet.mockResolvedValue(makeSettings({
      consent: 'contribute', enabled: true,
      writesPaused: { reason: 'contract_mismatch', server: '0.16.0', pinned: '0.15.0' },
    }));
    renderSection();
    const note = await screen.findByText(/Submitting and voting are paused/);
    expect(note.textContent?.replace(/\s+/g, ' ')).toBe(
      'Submitting and voting are paused: the AdSieve server uses API version 0.16.0 and this MinusPod expects 0.15.0. Update MinusPod. Patterns still sync.');
  });

  it.each([
    ['0.14.0', ' The server needs an update.'],
    ['0.16.0', ' Update MinusPod.'],
    ['0.15.0', ''],
  ])('names the side that needs the update for server %s', async (server, middle) => {
    mockGet.mockResolvedValue(makeSettings({
      consent: 'contribute', enabled: true,
      writesPaused: { reason: 'contract_mismatch', server, pinned: '0.15.0' },
    }));
    renderSection();
    const note = await screen.findByText(/Submitting and voting are paused/);
    expect(note.textContent?.replace(/\s+/g, ' ')).toBe(
      `Submitting and voting are paused: the AdSieve server uses API version ${server} and this MinusPod expects 0.15.0.${middle} Patterns still sync.`);
  });

  it('shows no pause notice while writes are not paused', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'contribute', enabled: true }));
    renderSection();
    await screen.findByRole('radiogroup', { name: 'AdSieve sharing' });
    expect(screen.queryByText(/are paused/)).toBeNull();
  });

  it('saves the chosen consent at once', async () => {
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('radio', { name: /Receive patterns/ }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ consent: 'receive' }));
  });

  it('shows schedule, categories and Sync now when receiving', async () => {
    mockGet.mockResolvedValue(makeSettings({
      consent: 'receive', enabled: true, nextSyncAt: '2030-01-02T03:04:00Z', lastSuccessAt: '2030-01-01T03:04:00Z',
      lastChanged: 4, categories: ['sponsor'], categoryBreakdown: { sponsor: 12 },
    }));
    renderSection();
    expect(await screen.findByRole('combobox', { name: 'Sync' })).toBeDefined();
    expect(screen.getByText(/4 patterns changed/)).toBeDefined();
    expect(screen.getByText('Next sync:')).toBeDefined();
    expect(screen.getByText('Sponsor (12)')).toBeDefined();
    expect((screen.getByRole('button', { name: 'Sync now' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText('Instance ID')).toBeNull();
  });

  it('saves a changed frequency and a changed category set', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, categories: ['sponsor', 'intro'] }));
    const user = userEvent.setup();
    renderSection();
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Sync' }), 'weekly');
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ frequency: 'weekly' }));
    await user.click(screen.getByRole('checkbox', { name: /Intro/ }));
    await user.click(screen.getByRole('button', { name: 'Save categories' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ categories: ['sponsor'] }));
  });

  it('disables contribute with a note when secret encryption is unavailable', async () => {
    mockGet.mockResolvedValue(makeSettings({ cryptoReady: false }));
    renderSection();
    const radio = await screen.findByRole('radio', { name: /Receive and contribute/ }) as HTMLInputElement;
    expect(radio.disabled).toBe(true);
    expect(screen.getByText(/Needs secret encryption/)).toBeDefined();
  });

  it('shows the neither state with Sync now off', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'neither' }));
    renderSection();
    expect(((await screen.findByRole('radio', { name: /Neither/ })) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText('Choose Receive patterns to sync.')).toBeDefined();
  });

  it('warns that a server change discards unsent votes', async () => {
    renderSection();
    expect(await screen.findByText(/discards votes and submissions that have not been sent/)).toBeDefined();
  });

  it('shows a rate limit hold from the system status', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'contribute', enabled: true }));
    mockSystem.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T00:00:00Z', holdSince: '2998-12-31T00:00:00Z' } });
    renderSection();
    expect(await screen.findByText(/AdSieve rate limit\. Votes and submissions resume/)).toBeDefined();
  });
});

describe('CommunityPatternsSection Sync now', () => {
  beforeEach(() => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
  });

  it('starts a sync', async () => {
    mockSync.mockResolvedValue({ started: true });
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Sync now' }));
    await waitFor(() => expect(mockSync).toHaveBeenCalled());
  });

  it('refreshes the pattern lists when the last success time changes, even if no poll saw running', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, lastSuccessAt: '2026-12-01T00:00:00Z' }));
    const client = makeClient();
    const spy = vi.spyOn(client, 'invalidateQueries');
    render(<QueryClientProvider client={client}><CommunityPatternsSection /></QueryClientProvider>);
    await screen.findByRole('button', { name: 'Sync now' });
    spy.mockClear();
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, lastSuccessAt: '2026-12-02T00:00:00Z' }));
    await client.invalidateQueries({ queryKey: COMMUNITY_SYNC_STATUS_KEY });
    await waitFor(() => {
      const keys = spy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0]);
      expect(keys).toContain('patterns');
      expect(keys).toContain('patternStats');
    });
  });

  it('refreshes the pattern lists when Sync now succeeds', async () => {
    mockSync.mockResolvedValue({ started: true });
    const client = makeClient();
    const spy = vi.spyOn(client, 'invalidateQueries');
    render(<QueryClientProvider client={client}><CommunityPatternsSection /></QueryClientProvider>);
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Sync now' }));
    await waitFor(() => {
      const keys = spy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0]);
      expect(keys).toContain('patterns');
    });
  });

  it('says a sync is already running on a 409', async () => {
    mockSync.mockRejectedValue(new ApiError('A sync is already running.', 409, { code: 'sync_in_progress' }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText('A sync is already running.')).toBeDefined();
  });

  it('asks for consent on a consent_required 409', async () => {
    mockSync.mockRejectedValue(new ApiError('x', 409, { code: 'consent_required' }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText('Choose Receive patterns before syncing.')).toBeDefined();
  });

  it('explains a 429', async () => {
    mockSync.mockRejectedValue(new ApiError('Too many', 429, { error: 'Too many' }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText(/limited to 6 times an hour/)).toBeDefined();
  });

  it('shows the running state and disables the button', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, running: true }));
    renderSection();
    const button = await screen.findByRole('button', { name: 'Syncing...' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText('Sync in progress.')).toBeDefined();
  });

  it('shows the last error only while no sync is running', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, running: true, lastError: 'server unreachable' }));
    const { unmount } = renderSection();
    await screen.findByRole('button', { name: 'Syncing...' });
    expect(screen.queryByText(/server unreachable/)).toBeNull();
    unmount();
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, running: false, lastError: 'server unreachable' }));
    renderSection();
    expect(await screen.findByText(/server unreachable/)).toBeDefined();
  });
});

describe('CommunityPatternsSection instance ID', () => {
  const settings = () => makeSettings({
    consent: 'contribute', enabled: true, instanceIdSet: true, publicSubmitterId: 'ab'.repeat(32),
  });

  it('keeps the private ID hidden until asked, then reveals it, and labels both IDs', async () => {
    mockGet.mockResolvedValue(settings());
    mockReveal.mockResolvedValue({ instanceId: 'cd'.repeat(32) });
    const user = userEvent.setup();
    renderSection();
    expect(await screen.findByTestId('public-submitter-id')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Copy public ID' })).toBeDefined();
    expect(screen.getByText('Private instance ID')).toBeDefined();
    expect(screen.getByTestId('instance-id-value').textContent).toBe('\u2022'.repeat(24));
    expect(screen.queryByText('cd'.repeat(32))).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Show' }));
    expect(await screen.findByText('cd'.repeat(32))).toBeDefined();
    await user.click(screen.getByRole('button', { name: 'Hide' }));
    expect(screen.queryByText('cd'.repeat(32))).toBeNull();
  });

  it('saves a pasted ID only when it is 64 hex characters', async () => {
    mockGet.mockResolvedValue(settings());
    const user = userEvent.setup();
    renderSection();
    const field = await screen.findByLabelText('Use an existing ID');
    const save = screen.getByRole('button', { name: 'Use this ID' }) as HTMLButtonElement;
    fireEvent.change(field, { target: { value: 'abc' } });
    expect(save.disabled).toBe(true);
    fireEvent.change(field, { target: { value: 'EF'.repeat(32) } });
    expect(save.disabled).toBe(false);
    await user.click(save);
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ instanceId: 'EF'.repeat(32) }));
  });

  it('refreshes System health after the instance ID changes', async () => {
    mockGet.mockResolvedValue(settings());
    const user = userEvent.setup();
    renderSection();
    const field = await screen.findByLabelText('Use an existing ID');
    await waitFor(() => expect(mockSystem).toHaveBeenCalled());
    const before = mockSystem.mock.calls.length;
    fireEvent.change(field, { target: { value: 'EF'.repeat(32) } });
    await user.click(screen.getByRole('button', { name: 'Use this ID' }));
    await waitFor(() => expect(mockSystem.mock.calls.length).toBeGreaterThan(before));
  });
});

describe('CommunityPatternsSection Remove all', () => {
  it('opens a ConfirmModal saying the patterns come back when receiving', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, nextSyncAt: '2030-01-02T03:04:00Z' }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Remove all AdSieve patterns' }));
    expect(screen.getByRole('dialog', { name: 'Remove all AdSieve patterns?' })).toBeDefined();
    expect(screen.getByTestId('purge-comes-back').textContent)
      .toMatch(/^The next sync downloads the current AdSieve patterns again, /);
  });

  it('says the patterns stay gone when receiving is off', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'neither' }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Remove all AdSieve patterns' }));
    expect(screen.getByRole('dialog', { name: 'Remove all AdSieve patterns?' })).toBeDefined();
    expect(screen.getByTestId('purge-comes-back').textContent)
      .toBe('Receiving is off, so they do not come back until you turn it on.');
  });

  it('reports when they come back after removing', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
    mockPurge.mockResolvedValue({ deleted: 3, comesBack: true, nextSyncAt: null });
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('button', { name: 'Remove all AdSieve patterns' }));
    await user.click(screen.getByRole('button', { name: 'Remove all patterns' }));
    expect(await screen.findByText(/Removed 3 AdSieve patterns\. They come back at the next sync/)).toBeDefined();
    expect(screen.queryByRole('dialog', { name: 'Remove all AdSieve patterns?' })).toBeNull();
  });

  it('warns when all categories are unchecked while dirty and shows inline Saved feedback', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true, categories: ['sponsor'] }));
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole('checkbox', { name: /Sponsor/ }));
    expect(screen.getByText('Select at least one category.')).toBeDefined();
    await user.click(screen.getByRole('checkbox', { name: /Intro/ }));
    expect(screen.queryByText('Select at least one category.')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Save categories' }));
    expect(await screen.findByText('Saved')).toBeDefined();
  });
});

describe('CommunityPatternsSection matching switch', () => {
  it('saves the kill switch on its own, without the draft Save', async () => {
    mockUpdate.mockResolvedValue(makeSettings({ communityPatternsMatchingEnabled: false }));
    const user = userEvent.setup();
    renderSection();
    const toggle = await screen.findByRole('switch', { name: 'Use AdSieve patterns to find ads' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    await user.click(toggle);
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ communityPatternsMatchingEnabled: false }));
  });

  it('shows the help text', async () => {
    renderSection();
    expect(await screen.findByText(/When off, AdSieve patterns stay but are not matched/)).toBeDefined();
  });
});

describe('CommunityPatternsSection loading placeholder', () => {
  it('shows row skeletons instead of a Loading line while the query is pending', async () => {
    mockGet.mockReturnValueOnce(new Promise(() => {}));
    renderSection();
    expect(await screen.findByTestId('skeleton-rows')).toBeTruthy();
    expect(screen.queryByText('Loading...')).toBeNull();
  });

  it('drops the skeletons once the settings land', async () => {
    mockGet.mockResolvedValue(makeSettings());
    renderSection();
    await screen.findByRole('radiogroup', { name: 'AdSieve sharing' });
    expect(screen.queryByTestId('skeleton-rows')).toBeNull();
  });
});

describe('CommunityPatternsSection server change confirmation', () => {
  async function typeUrl(value: string) {
    const input = await screen.findByLabelText('Server URL');
    fireEvent.change(input, { target: { value } });
    return input as HTMLInputElement;
  }

  it('sends nothing until Change server is confirmed', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
    renderSection();
    await typeUrl('https://other.example.org:8443/api');
    await userEvent.click(screen.getByRole('button', { name: 'Save URL' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the AdSieve server?' });
    expect(mockUpdate).not.toHaveBeenCalled();
    expect(dialog.textContent).toContain('Patterns download again from other.example.org:8443.');
    expect(dialog.textContent).toContain('Patterns the new server does not list are removed at the next sync, except ones you protected or edited.');
    expect(dialog.textContent).not.toContain('instance ID');
    await userEvent.click(screen.getByRole('button', { name: 'Change server' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ serverUrl: 'https://other.example.org:8443/api' }));
  });

  it('names the instance ID and the discard for a contributing instance on a new host', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'contribute', enabled: true }));
    renderSection();
    await typeUrl('https://other.example.org');
    await userEvent.click(screen.getByRole('button', { name: 'Save URL' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the AdSieve server?' });
    expect(dialog.textContent).toContain('Your instance ID will be sent to other.example.org with your next vote or submission.');
    expect(dialog.textContent).toContain('Patterns download again from the new server, and votes and submissions that have not been sent are discarded.');
  });

  it('uses only the first sentence when the host stays the same', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'contribute', enabled: true }));
    renderSection();
    await typeUrl('https://pattern.example.com/v2');
    await userEvent.click(screen.getByRole('button', { name: 'Save URL' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the AdSieve server?' });
    expect(dialog.textContent).toContain('Patterns download again from pattern.example.com.');
    expect(dialog.textContent).not.toContain('discarded');
    expect(dialog.textContent).not.toContain('removed at the next sync');
    expect(dialog.textContent).not.toContain('instance ID');
  });

  it('keeps the typed URL and sends nothing on Cancel and on Escape', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
    renderSection();
    const input = await typeUrl('https://other.example.org');
    const save = screen.getByRole('button', { name: 'Save URL' });
    await userEvent.click(save);
    await screen.findByRole('dialog');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(input.value).toBe('https://other.example.org');
    await userEvent.click(save);
    await screen.findByRole('dialog');
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(input.value).toBe('https://other.example.org');
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it('shows no dialog and keeps Save URL disabled while the URL is unchanged', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
    renderSection();
    await typeUrl('https://pattern.example.com');
    expect((screen.getByRole('button', { name: 'Save URL' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('saves an unparseable URL directly so the server validation message shows', async () => {
    mockGet.mockResolvedValue(makeSettings({ consent: 'receive', enabled: true }));
    mockUpdate.mockRejectedValue(new Error('invalid server URL'));
    renderSection();
    await typeUrl('not a url');
    await userEvent.click(screen.getByRole('button', { name: 'Save URL' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ serverUrl: 'not a url' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
