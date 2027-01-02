import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ConfigurationTransferSection from './ConfigurationTransferSection';
import { LISTENING_STORAGE_KEY, rememberSaved, readSaved } from '../../hooks/useListeningProgress';

const mocks = vi.hoisted(() => ({
  apply: vi.fn(),
  download: vi.fn(),
  preview: vi.fn(),
}));

vi.mock('../../api/configTransfer', () => ({
  applyConfigImport: (...args: unknown[]) => mocks.apply(...args),
  downloadRuntimeConfig: (...args: unknown[]) => mocks.download(...args),
  previewConfigImport: (...args: unknown[]) => mocks.preview(...args),
}));

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  render(
    <QueryClientProvider client={client}>
      <ConfigurationTransferSection />
    </QueryClientProvider>,
  );
  return invalidate;
}

const document = {
  format: 'minuspod-runtime-config',
  formatVersion: 1,
  appVersion: '2.98.2',
  exportedAt: '2026-10-08T00:00:00Z',
  containsSecrets: true,
  settings: {},
  feeds: [{ slug: 'example-feed', feedType: 'subscribed', settings: { source_url: 'https://example.com/feed.xml' } }],
};

const preview = {
  previewToken: 'digest', scope: 'everything', settings: [],
  changedSettings: [
    { kind: 'setting', key: 'openai_api_key', secret: true, clearsCredential: false, blockedByEnvCredential: false },
    { kind: 'setting', key: 'openai_base_url', secret: false, clearsCredential: true, blockedByEnvCredential: false },
    { kind: 'setting', key: 'whisper_api_base_url', secret: false, clearsCredential: false, blockedByEnvCredential: true },
  ],
  addedFeeds: ['example-feed'], updatedFeeds: [], skippedUnknownSettings: [],
  preservesTargetOnlyFeeds: true, warning: 'Contains credentials.',
  warnings: [], selectedFeedSlugs: ['example-feed'],
};

describe('ConfigurationTransferSection', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.preview.mockResolvedValue(preview);
    mocks.apply.mockResolvedValue({ message: 'Configuration imported', warnings: [] });
  });

  it('requires the credential warning acknowledgment before download', async () => {
    renderSection();
    const download = screen.getByRole('button', { name: 'Download configuration JSON' });
    expect((download as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole('checkbox'));
    await userEvent.click(download);
    await waitFor(() => expect(mocks.download).toHaveBeenCalledOnce());
  });

  it('previews selected JSON, masks credential values, applies and refreshes queries', async () => {
    const invalidate = renderSection();
    const upload = screen.getByLabelText('Import configuration JSON');
    const file = new File([JSON.stringify(document)], 'settings.json', { type: 'application/json' });
    await userEvent.upload(upload, file);
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));

    expect(await screen.findByText(/3 changed settings, 1 new feed/)).toBeDefined();
    expect(screen.getByText('Setting: openai_api_key (credential)')).toBeDefined();
    expect(screen.getByText('Setting: openai_base_url')).toBeDefined();
    expect(screen.getAllByText('stored key will be cleared')).toHaveLength(1);
    expect(screen.getAllByText('not changed, key is set by the environment')).toHaveLength(1);
    expect(screen.getByText('New feed: example-feed')).toBeDefined();
    expect(screen.queryByText(/secret-value|api-key-value/)).toBeNull();
    expect(mocks.preview).toHaveBeenCalledWith({ document, scope: 'everything' });

    await userEvent.click(screen.getByRole('button', { name: 'Apply import' }));
    await waitFor(() => expect(mocks.apply).toHaveBeenCalledWith({
      document, scope: 'everything', previewToken: 'digest',
    }));
    expect(invalidate).toHaveBeenCalledOnce();
    expect((await screen.findByRole('status')).textContent).toContain('Configuration imported.');
  });

  it('keeps the selected file when preview fails', async () => {
    mocks.preview.mockRejectedValue(new Error('Preview rejected'));
    renderSection();
    const file = new File([JSON.stringify(document)], 'settings.json', { type: 'application/json' });
    await userEvent.upload(screen.getByLabelText('Import configuration JSON'), file);
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Preview rejected');
    expect(screen.getByText('Selected: settings.json')).toBeDefined();
  });

  it('locks selections while previewing and applying, then shows refresh warnings', async () => {
    let finishPreview!: (value: typeof preview) => void;
    let finishApply!: (value: { warnings: string[] }) => void;
    mocks.preview.mockImplementation(() => new Promise((resolve) => { finishPreview = resolve; }));
    mocks.apply.mockImplementation(() => new Promise((resolve) => { finishApply = resolve; }));
    renderSection();
    const fileInput = screen.getByLabelText('Import configuration JSON') as HTMLInputElement;
    const scope = screen.getByLabelText('Import scope') as HTMLSelectElement;
    await userEvent.upload(fileInput, new File([JSON.stringify(document)], 'settings.json', { type: 'application/json' }));
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    expect(fileInput.disabled).toBe(true);
    expect(scope.disabled).toBe(true);
    await act(async () => { finishPreview(preview); });
    expect(fileInput.disabled).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: 'Apply import' }));
    expect(fileInput.disabled).toBe(true);
    expect(scope.disabled).toBe(true);
    await act(async () => { finishApply({ warnings: ['Feed refresh needs another attempt.'] }); });
    expect(screen.getByText('Feed refresh needs another attempt.')).toBeDefined();
    expect(scope.disabled).toBe(false);
  });

  it('keeps the newest file when a previous file finishes reading later', async () => {
    let finishOld!: (value: string) => void;
    renderSection();
    const oldFile = new File(['{}'], 'old.json', { type: 'application/json' });
    Object.defineProperty(oldFile, 'text', { value: () => new Promise<string>((resolve) => { finishOld = resolve; }) });
    const input = screen.getByLabelText('Import configuration JSON');
    await userEvent.upload(input, oldFile);
    await userEvent.upload(input, new File([JSON.stringify(document)], 'new.json', { type: 'application/json' }));
    await act(async () => { finishOld(JSON.stringify({ ...document, feeds: [] })); });
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    await waitFor(() => expect(mocks.preview).toHaveBeenCalledWith({ document, scope: 'everything' }));
    expect(screen.getByText('Selected: new.json')).toBeDefined();
  });

  it('rejects malformed feed objects and oversized files before preview', async () => {
    renderSection();
    const input = screen.getByLabelText('Import configuration JSON');
    await userEvent.upload(input, new File([JSON.stringify({ ...document, feeds: [{ slug: {} }] })], 'bad.json', { type: 'application/json' }));
    expect((await screen.findByRole('alert')).textContent).toContain('not a MinusPod');
    const oversized = new File(['{}'], 'large.json', { type: 'application/json' });
    Object.defineProperty(oversized, 'size', { value: 10 * 1024 * 1024 + 1 });
    const read = vi.fn();
    Object.defineProperty(oversized, 'text', { value: read });
    await userEvent.upload(input, oversized);
    expect((await screen.findByRole('alert')).textContent).toContain('10 MiB');
    expect(read).not.toHaveBeenCalled();
    expect(mocks.preview).not.toHaveBeenCalled();
  });

  it('accepts youtube feeds and summarizes listening progress separately from unknown settings', async () => {
    const ytDoc = {
      ...document,
      feeds: [{ slug: 'yt-show', feedType: 'youtube', settings: {} }],
      listening: {
        progress: [{ slug: 'yt-show', episodeId: 'ep1', positionSeconds: 90, played: false }],
        upNext: { items: [{ slug: 'yt-show', episodeId: 'ep1' }] },
      },
    };
    mocks.preview.mockResolvedValue({
      ...preview,
      addedFeeds: ['yt-show'],
      skippedUnknownSettings: ['legacy_flag', 'listening.progress[0]', 'listening.upNext.items'],
    });
    renderSection();
    const input = screen.getByLabelText('Import configuration JSON');
    await userEvent.upload(input, new File([JSON.stringify(ytDoc)], 'yt.json', { type: 'application/json' }));
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));

    expect(await screen.findByText(/1 listening position, 1 Up next item/)).toBeDefined();
    expect(screen.getByText(/Unknown settings skipped: legacy_flag/)).toBeDefined();
    expect(screen.getByText(/Listening entries skipped \(1 position, Up next\)/)).toBeDefined();
  });

  it('deduplicates feed slugs, ignores non-array listening fields, and keeps the browser positions on apply', async () => {
    rememberSaved('example-feed/ep-1', { positionSeconds: 90, durationSeconds: 600, played: false, mediaVersion: null, savedAt: 10 });
    const dupDoc = {
      ...document,
      feeds: [
        { slug: 'dup-feed', feedType: 'subscribed', settings: {} },
        { slug: 'dup-feed', feedType: 'subscribed', settings: {} },
      ],
      listening: { progress: 'not-an-array', upNext: { items: 'bad' }, statistics: {}, items: null },
    };
    renderSection();
    const input = screen.getByLabelText('Import configuration JSON');
    await userEvent.upload(input, new File([JSON.stringify(dupDoc)], 'dup.json', { type: 'application/json' }));
    await userEvent.selectOptions(screen.getByLabelText('Import scope'), 'feeds');
    expect(screen.getAllByText('dup-feed')).toHaveLength(1);
    await userEvent.selectOptions(screen.getByLabelText('Import scope'), 'everything');
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    expect(await screen.findByText(/3 changed settings, 1 new feed/)).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Apply import' }));
    await waitFor(() => expect(mocks.apply).toHaveBeenCalledOnce());
    expect(readSaved('example-feed/ep-1')?.positionSeconds).toBe(90);
    expect(localStorage.getItem(LISTENING_STORAGE_KEY)).not.toBeNull();
  });

  it('summarizes a 3.0 file per username and groups skipped entries by username', async () => {
    const doc = {
      ...document,
      listening: {
        profiles: {
          owner: { progress: [{}, {}], upNext: { items: [{}] } },
          'alex-k': { progress: [{}], statistics: [{}, {}, {}] },
        },
      },
    };
    mocks.preview.mockResolvedValue({
      ...preview,
      skippedUnknownSettings: ['listening.profiles.alex-k.progress[3]', 'listening.profiles.alex-k.upNext.items[0]', 'listening.profiles.owner.libraryId', 'listening.profiles.a.b.items[1]'],
    });
    renderSection();
    await userEvent.upload(screen.getByLabelText('Import configuration JSON'), new File([JSON.stringify(doc)], 'v3.json', { type: 'application/json' }));
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    expect(await screen.findByText('Listening for owner: 2 listening positions, 1 Up next item')).toBeDefined();
    expect(screen.getByText('Listening for alex-k: 1 listening position, 3 statistics days')).toBeDefined();
    expect(screen.getByText(/Listening entries skipped for alex-k \(1 position, Up next\)/)).toBeDefined();
    expect(screen.getByText(/Listening entries skipped for owner \(1 other field\)/)).toBeDefined();
    expect(screen.getByText(/Listening entries skipped for a\.b \(1 shared item\)/)).toBeDefined();
    expect(screen.queryByText(/first profile/)).toBeNull();
  });

  it('states that a 2.x listening section imports into the first profile', async () => {
    const doc = { ...document, listening: { progress: [{}] } };
    renderSection();
    await userEvent.upload(screen.getByLabelText('Import configuration JSON'), new File([JSON.stringify(doc)], 'v2.json', { type: 'application/json' }));
    await userEvent.click(screen.getByRole('button', { name: 'Preview import' }));
    expect(await screen.findByText(/which imports into the first profile/)).toBeDefined();
  });
});
