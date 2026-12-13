import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AdSieveSharePanel, canSharePattern } from './AdSieveSharePanel';
import type { AdPattern, BundlePreview } from '../api/patterns';
import { submissionEntry } from '../test/submission';

const dd = (label: string) => screen.getByText(label, { selector: 'dt' }).nextElementSibling?.textContent;

const mockPreview = vi.fn();
const mockSubmit = vi.fn();
const mockOutbox = vi.fn();
const mockSync = vi.fn();
const mockStatus = vi.fn();

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  previewExportBundle: (...a: unknown[]) => mockPreview(...a),
}));
vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  getCommunitySyncStatus: (...a: unknown[]) => mockSync(...a),
  submitCommunityPatterns: (...a: unknown[]) => mockSubmit(...a),
  getCommunityOutbox: (...a: unknown[]) => mockOutbox(...a),
}));
vi.mock('../api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/settings')>()),
  getSystemStatus: (...a: unknown[]) => mockStatus(...a),
}));
vi.mock('./AdSieveCleanupFirst', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./AdSieveCleanupFirst')>()),
  AdSieveCleanupFirst: ({ trailing }: { trailing?: React.ReactNode }) => <div>cleanup step{trailing}</div>,
}));

const pattern: AdPattern = {
  id: 7, scope: 'global', network_id: null, podcast_id: null, dai_platform: null,
  text_template: 'Brought to you by Acme. Visit example.com for a deal.', intro_variants: '[]', outro_variants: '[]',
  sponsor: 'Acme', confirmation_count: 2, false_positive_count: 0, last_matched_at: null,
  created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null, is_active: true, can_split: false,
  disabled_at: null, disabled_reason: null, source: 'local',
};

const body = {
  text_template: pattern.text_template!, source_language: 'en', sponsor: 'Acme', category: 'sponsor', tier: 'all' as const,
};
const readyPreview = (over: Partial<BundlePreview> = {}): BundlePreview => ({
  ready: [7], warnings: [], tiers: [{ id: 7, allowed: ['all', 'network'], narrowest: 'network' }],
  submissions: [submissionEntry(7, 'network', { ...body, tier: 'network', network_id: 'example-network' })],
  dedupe: [{ id: 7, band: 'new', communityId: null, similarity: null }], rejected: [],
  omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0, submitted: 0 },
  ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1, ...over,
});

function renderPanel(props: Partial<Parameters<typeof AdSieveSharePanel>[0]> = {}, p: AdPattern = pattern) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AdSieveSharePanel pattern={p} active unsaved={false} {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  mockPreview.mockResolvedValue(readyPreview());
  mockSync.mockResolvedValue({ consent: 'contribute', writesPaused: null, running: false });
  mockStatus.mockResolvedValue({});
  mockSubmit.mockResolvedValue({ items: [{ id: 7, outboxId: 11, outcome: 'queued' }] });
  mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 7, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] });
});

describe('canSharePattern', () => {
  it('allows own patterns and edited AdSieve patterns only', () => {
    expect(canSharePattern({ source: 'local' })).toBe(true);
    expect(canSharePattern({ source: 'imported' })).toBe(true);
    expect(canSharePattern({ source: 'community', adsieveEditState: 'edited' })).toBe(true);
    expect(canSharePattern({ source: 'community', adsieveEditState: 'unedited' })).toBe(false);
    expect(canSharePattern({ source: 'sponsorblock' })).toBe(false);
  });
});

describe('AdSieveSharePanel', () => {
  it('checks the pattern only once the tab is opened', async () => {
    const { rerender } = renderPanel({ active: false });
    expect(mockPreview).not.toHaveBeenCalled();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(<QueryClientProvider client={client}><AdSieveSharePanel pattern={pattern} active unsaved={false} /></QueryClientProvider>);
    await screen.findByText('Ready');
    expect(mockPreview).toHaveBeenCalledWith([7], undefined, undefined);
  });

  it('shows Ready, the exact fields, the narrowest tier preselected and sends with that tier', async () => {
    renderPanel();
    expect(await screen.findByText('Ready')).toBeDefined();
    expect(screen.getByText('What will be sent')).toBeDefined();
    expect(screen.getByText('Acme')).toBeDefined();
    expect(screen.getByText('New to AdSieve')).toBeDefined();
    expect((screen.getByRole('combobox', { name: 'Share at' }) as HTMLSelectElement).value).toBe('network');
    await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
    expect(mockSubmit).toHaveBeenCalledWith([{ id: 7, tier: 'network' }]);
    expect(await screen.findByText('Published')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
    expect(screen.getByText('What was sent')).toBeDefined();
  });

  it('labels the button Share with a tooltip, and Sharing... while sending', async () => {
    let resolve: (v: unknown) => void = () => {};
    mockSubmit.mockReturnValue(new Promise((r) => { resolve = r; }));
    renderPanel();
    const button = await screen.findByRole('button', { name: 'Share to AdSieve' });
    expect(button.textContent).toBe('Share');
    expect(button.getAttribute('title')).toBe('Share to AdSieve');
    expect(button.querySelector('svg')).not.toBeNull();
    await userEvent.click(button);
    expect((await screen.findByRole('button', { name: 'Sharing...' })).textContent).toBe('Sharing...');
    resolve({ items: [{ id: 7, outboxId: 11, outcome: 'queued' }] });
    await screen.findByText('Published');
  });

  it('shows the category label the app uses and the tier name apart from its id', async () => {
    mockPreview.mockResolvedValue(readyPreview({
      submissions: [submissionEntry(7, 'show', { ...body, category: 'cross_promo', tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' })],
    }));
    renderPanel();
    await screen.findByText('Ready');
    expect(dd('Category')).toBe('Cross-promo');
    expect(dd('Tier')).toBe('Show');
    expect(dd('Show ID')).toBe('a1b2c3d4-0000-4000-8000-000000000001');
  });

  it('names the network on its own row', async () => {
    renderPanel();
    await screen.findByText('Ready');
    expect(dd('Tier')).toBe('Network');
    expect(dd('Network')).toBe('example-network');
  });

  it('checks again when another tier is chosen', async () => {
    renderPanel();
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Share at' }), 'all');
    await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], undefined, { 7: 'all' }));
  });

  it('lists warnings under Ready with warnings', async () => {
    mockPreview.mockResolvedValue(readyPreview({ warnings: [{ id: 7, sponsor: 'Acme', warnings: [{ code: 'w', message: 'Short text.' }] }] }));
    renderPanel();
    expect(await screen.findByText('Ready with warnings')).toBeDefined();
    expect(screen.getByText('Short text.')).toBeDefined();
  });

  it('shows Not ready with the reasons and no Send button', async () => {
    mockPreview.mockResolvedValue(readyPreview({
      ready: [], submissions: [], tiers: [], dedupe: [], rejected: [{ id: 7, sponsor: 'Acme', reasons: ['Too short to share.'], code: 'tier' }],
    }));
    renderPanel();
    expect(await screen.findByText('Not ready')).toBeDefined();
    expect(screen.getByText('Too short to share.')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
  });

  it('shows a pattern from a local feed as Not ready with the local feed reason', async () => {
    const reason = 'This pattern comes from a local feed, which is not shared.';
    mockPreview.mockResolvedValue(readyPreview({
      ready: [], submissions: [], tiers: [], dedupe: [], rejected: [{ id: 7, sponsor: 'Acme', reasons: [reason], code: 'local_feed' }], rejected_count: 1,
    }));
    renderPanel();
    expect(await screen.findByText('Not ready')).toBeDefined();
    expect(screen.getByText(reason)).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit sponsor' })).toBeNull();
  });

  it('offers the sponsor editor on a pattern the sponsor can fix, and shows the fix', async () => {
    mockPreview.mockImplementation(async (_ids: number[], overrides?: Record<number, unknown>) => (
      overrides?.[7]
        ? readyPreview()
        : readyPreview({ ready: [], submissions: [], tiers: [], dedupe: [], rejected: [{ id: 7, sponsor: 'Acme', reasons: ['sponsor name is not in the text'], code: 'invalid' }] })
    ));
    renderPanel();
    await screen.findByText('Not ready');
    await userEvent.click(screen.getByRole('button', { name: 'Edit sponsor' }));
    expect(screen.getByLabelText('Sponsor')).toBeDefined();
    fireEvent.change(screen.getByLabelText('Sponsor'), { target: { value: 'Acme Inc' } });
    expect(await screen.findByText('Ready', {}, { timeout: 3000 })).toBeDefined();
  });

  it('applies a suggested sponsor through the same override and checks it again', async () => {
    const SPELLING = { code: 'sponsor_spelling', message: 'AdSieve lists this sponsor as Acme Co', suggestion: 'Acme Co' };
    mockPreview.mockImplementation(async (_ids: number[], overrides?: Record<number, { sponsor?: string }>) => (
      overrides?.[7]?.sponsor === 'Acme Co'
        ? readyPreview({ submissions: [submissionEntry(7, 'network', { ...body, sponsor: 'Acme Co', tier: 'network', network_id: 'example-network' })] })
        : readyPreview({ warnings: [{ id: 7, sponsor: 'Acme', warnings: [SPELLING] }], warning_count: 1 })
    ));
    renderPanel();
    expect(await screen.findByText(/AdSieve lists this sponsor as Acme Co/)).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Use Acme Co' }));
    expect((screen.getByLabelText('Sponsor') as HTMLInputElement).value).toBe('Acme Co');
    await waitFor(() => expect(screen.queryByText(/AdSieve lists this sponsor as/)).toBeNull(), { timeout: 3000 });
    expect(mockPreview).toHaveBeenLastCalledWith([7], { 7: { sponsor: 'Acme Co' } }, undefined);
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull();
  });

  it('keeps the editor toggle off a Not ready pattern an edit cannot fix', async () => {
    mockPreview.mockResolvedValue(readyPreview({
      ready: [], submissions: [], tiers: [], dedupe: [], rejected: [{ id: 7, sponsor: 'Acme', reasons: ['Too close.'], code: 'variant' }],
    }));
    renderPanel();
    await screen.findByText('Not ready');
    expect(screen.queryByRole('button', { name: 'Edit sponsor' })).toBeNull();
  });

  it('explains a pattern the check leaves out', async () => {
    mockPreview.mockResolvedValue(readyPreview({
      ready: [], submissions: [], tiers: [], dedupe: [], omitted_count: 1, omitted_reasons: { disabled: 1, unused: 0, submitted: 0 },
    }));
    renderPanel();
    expect(await screen.findByText('This pattern is turned off, so it cannot be shared.')).toBeDefined();
  });

  it('explains a pattern that waits for its automatic review', async () => {
    mockPreview.mockResolvedValue(readyPreview({
      ready: [], submissions: [], tiers: [], dedupe: [], omitted_count: 1, omitted_reasons: { disabled: 0, unused: 0, submitted: 0, queued: 1 },
    }));
    renderPanel();
    expect(await screen.findByText('This pattern is waiting for its automatic review, so it cannot be shared.')).toBeDefined();
  });

  it('asks to save first and disables Send while edits are unsaved', async () => {
    renderPanel({ unsaved: true });
    expect(await screen.findByText('Save your changes before sharing.')).toBeDefined();
    await screen.findByText('Ready');
    expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the version pause and disables Send', async () => {
    mockSync.mockResolvedValue({ consent: 'contribute', writesPaused: { reason: 'version', server: '2', pinned: '1' }, running: false });
    renderPanel();
    expect(await screen.findByText(/Submitting and voting are paused/)).toBeDefined();
    await screen.findByText('Ready');
    expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the rate limit and keeps Send enabled, since sends queue', async () => {
    mockStatus.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T00:00:00Z', holdSince: null } });
    renderPanel();
    expect(await screen.findByText(/AdSieve is rate limiting this instance until/)).toBeDefined();
    await screen.findByText('Ready');
    expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('shows the Submitted state and when it was sent, with no check and no Send', async () => {
    renderPanel({}, { ...pattern, community_submit_result: 'created', community_submitted_at: '2026-11-01T10:00:00Z' });
    expect(await screen.findByText('Submitted')).toBeDefined();
    expect(screen.getByText(/^Sent /)).toBeDefined();
    expect(mockPreview).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
  });

  it('shows Submitted as a variant', async () => {
    renderPanel({}, { ...pattern, source: 'community', adsieveEditState: 'edited', community_submit_result: 'variant', community_submitted_at: '2026-11-01T10:00:00Z' });
    expect(await screen.findByText('Submitted as a variant')).toBeDefined();
  });

  it('shows a rejected pattern as Rejected by AdSieve and lets it be checked again', async () => {
    renderPanel({}, { ...pattern, community_submit_result: 'rejected', community_submitted_at: '2026-11-01T10:00:00Z' });
    expect(await screen.findByText('Rejected by AdSieve')).toBeDefined();
    expect(screen.getByText(/Edit it and share it again\./)).toBeDefined();
    await screen.findByText('Ready');
    expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('lets a pattern be shared again after the server rejected the send it just made', async () => {
    mockOutbox.mockImplementation(async (ids: number[]) => ({ items: [ids[0] === 11
      ? { id: 11, kind: 'submit', patternId: 7, status: 'failed', result: { reasons: [] }, lastError: 'rejected', nextAttemptAt: null }
      : { id: 12, kind: 'submit', patternId: 7, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] }));
    mockSubmit.mockResolvedValueOnce({ items: [{ id: 7, outboxId: 11, outcome: 'queued' }] })
      .mockResolvedValueOnce({ items: [{ id: 7, outboxId: 12, outcome: 'queued' }] });
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: 'Share to AdSieve' }));
    expect(await screen.findByText('Rejected')).toBeDefined();
    const again = await screen.findByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement;
    expect(again.disabled).toBe(false);
    await userEvent.click(again);
    expect(mockSubmit).toHaveBeenCalledTimes(2);
    expect(await screen.findByText('Published')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
  });

  it('shows the row own reason and offers Share again when the saved payload could not be read', async () => {
    const reason = 'The saved submission could not be read, so it was not sent.';
    mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 7, status: 'failed', result: null, lastError: reason, nextAttemptAt: null }] });
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: 'Share to AdSieve' }));
    expect(await screen.findByText('Not sent')).toBeDefined();
    expect(screen.getByText(reason)).toBeDefined();
    expect((await screen.findByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    ['created', 'Published'],
    ['variant', 'Variant published'],
    ['duplicate', 'Counted as an upvote'],
  ])('keeps Share hidden after the send ended as %s', async (result, label) => {
    mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 7, status: 'done', result: { result }, lastError: null, nextAttemptAt: null }] });
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: 'Share to AdSieve' }));
    expect(await screen.findByText(label)).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Share to AdSieve' })).toBeNull();
  });

  it('shows a failed check with a retry instead of a verdict', async () => {
    mockPreview.mockRejectedValueOnce(new Error('boom'));
    renderPanel();
    expect(await screen.findByRole('alert')).toBeDefined();
    expect(screen.queryByText('Ready')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByText('Ready')).toBeDefined();
  });
  describe('sponsor editor', () => {
    const sponsorWarning = { id: 7, sponsor: 'Acme', warnings: [{ code: 'other', message: 'check the sponsor' }] };
    const editToggle = () => screen.queryByRole('button', { name: /Edit sponsor|Close edit/ });

    it('shows the control with What will be sent, closed at first, and says the edit is per submission', async () => {
      renderPanel();
      await screen.findByText('Ready');
      expect(editToggle()?.getAttribute('aria-expanded')).toBe('false');
      expect(screen.queryByLabelText('Sponsor')).toBeNull();
      await userEvent.click(editToggle()!);
      expect(screen.getByLabelText('Sponsor')).toBeDefined();
      expect(screen.getByText(/apply to this submission only/)).toBeDefined();
      expect(editToggle()?.textContent).toBe('Close edit');
    });

    it('checks again with the override and drops the warning it fixes', async () => {
      mockPreview.mockImplementation(async (_ids: number[], overrides?: Record<number, { sponsor?: string }>) => (
        overrides?.[7]?.sponsor
          ? readyPreview()
          : readyPreview({ warnings: [sponsorWarning], warning_count: 1 })
      ));
      renderPanel();
      await screen.findByText('check the sponsor');
      await userEvent.click(editToggle()!);
      fireEvent.change(screen.getByLabelText('Sponsor'), { target: { value: 'Acme Inc' } });
      await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], { 7: { sponsor: 'Acme Inc' } }, undefined));
      await waitFor(() => expect(screen.queryByText('check the sponsor')).toBeNull());
      expect(screen.getByLabelText('Sponsor')).toBeDefined();
    });

    it('starts from the stored sponsor, shows the typed override and compares with the stored values', async () => {
      const stored = { sponsor: 'Bad Name!', aliases: [] };
      mockPreview.mockImplementation(async (_ids: number[], overrides?: Record<number, { sponsor?: string }>) => readyPreview({
        submissions: [{ ...submissionEntry(7, 'network', { ...body, sponsor: overrides?.[7]?.sponsor ?? stored.sponsor, tier: 'network', network_id: 'example-network' }), base: stored }],
      }));
      renderPanel();
      await screen.findByText('Ready');
      await userEvent.click(editToggle()!);
      const field = screen.getByLabelText('Sponsor') as HTMLInputElement;
      expect(field.value).toBe('Bad Name!');
      fireEvent.change(field, { target: { value: 'Acme' } });
      expect(field.value).toBe('Acme');
      await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], { 7: { sponsor: 'Acme' } }, undefined));
      fireEvent.change(field, { target: { value: 'Bad Name!' } });
      await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], undefined, undefined));
      expect(field.value).toBe('Bad Name!');
    });

    it('sends with the override once the check has caught up', async () => {
      renderPanel();
      await screen.findByText('Ready');
      await userEvent.click(editToggle()!);
      fireEvent.change(screen.getByLabelText('Aliases'), { target: { value: 'Acme Corp' } });
      const share = screen.getByRole('button', { name: 'Share to AdSieve' });
      expect((share as HTMLButtonElement).disabled).toBe(true);
      await waitFor(() => expect((share as HTMLButtonElement).disabled).toBe(false));
      await userEvent.click(share);
      expect(mockSubmit).toHaveBeenCalledWith([{ id: 7, tier: 'network', overrides: { sponsor_aliases: ['Acme Corp'] } }]);
    });

    it('is hidden once the pattern is submitted and after it is sent', async () => {
      const { unmount } = renderPanel({}, { ...pattern, community_submit_result: 'created', community_submitted_at: '2026-11-01T10:00:00Z' });
      await screen.findByText('Submitted');
      expect(editToggle()).toBeNull();
      unmount();
      renderPanel();
      await screen.findByText('Ready');
      await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
      await screen.findByText('Published');
      expect(editToggle()).toBeNull();
    });

    it('is hidden for a show-level pattern with no sponsor', async () => {
      mockPreview.mockResolvedValue(readyPreview({
        submissions: [submissionEntry(7, 'show', { ...body, sponsor: undefined, category: 'cross_promo', tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' })],
      }));
      renderPanel();
      await screen.findByText('Ready');
      expect(editToggle()).toBeNull();
    });

    it('is disabled while the Details tab has unsaved edits', async () => {
      renderPanel({ unsaved: true });
      await screen.findByText('Ready');
      expect((editToggle() as HTMLButtonElement).disabled).toBe(true);
    });

    it('is disabled while the send is pending', async () => {
      mockSubmit.mockReturnValue(new Promise(() => {}));
      renderPanel();
      await screen.findByText('Ready');
      await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
      await waitFor(() => expect((editToggle() as HTMLButtonElement).disabled).toBe(true));
    });

    it('keeps the editor reachable when an edit makes the pattern not ready', async () => {
      mockPreview.mockImplementation(async (_ids: number[], overrides?: Record<number, unknown>) => (
        overrides?.[7]
          ? readyPreview({ ready: [], submissions: [], rejected: [{ id: 7, sponsor: 'Acme', reasons: ['sponsor name is not in the text'], code: 'invalid' }] })
          : readyPreview()
      ));
      renderPanel();
      await screen.findByText('Ready');
      await userEvent.click(editToggle()!);
      fireEvent.change(screen.getByLabelText('Sponsor'), { target: { value: 'Acme Inc' } });
      await screen.findByText('sponsor name is not in the text');
      expect(screen.getByLabelText('Sponsor')).toBeDefined();
    });

    describe('prefill', () => {
      const withAliases = readyPreview({
        submissions: [submissionEntry(7, 'network', { ...body, tier: 'network', network_id: 'example-network', sponsor_aliases: ['Acme Corp', 'ACME'] })],
      });
      const sentOverride = (overrides?: Record<number, { sponsor?: string; sponsor_aliases?: string[] }>) => (overrides?.[7]
        ? readyPreview({ submissions: [{ ...submissionEntry(7, 'network', { ...body, tier: 'network', network_id: 'example-network', sponsor_aliases: ['Acme Corp', 'ACME'] }), base: withAliases.submissions[0].base }] })
        : withAliases);

      it('opens with the sponsor and aliases the body carries', async () => {
        mockPreview.mockImplementation(async (_ids: number[], o?: Record<number, never>) => sentOverride(o));
        renderPanel();
        await screen.findByText('Ready');
        await userEvent.click(editToggle()!);
        expect((screen.getByLabelText('Sponsor') as HTMLInputElement).value).toBe('Acme');
        expect((screen.getByLabelText('Aliases') as HTMLInputElement).value).toBe('Acme Corp, ACME');
      });

      it('sends no override when the editor is untouched', async () => {
        mockPreview.mockImplementation(async (_ids: number[], o?: Record<number, never>) => sentOverride(o));
        renderPanel();
        await screen.findByText('Ready');
        await userEvent.click(editToggle()!);
        await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
        expect(mockSubmit).toHaveBeenCalledWith([{ id: 7, tier: 'network' }]);
        expect(mockPreview).toHaveBeenCalledTimes(1);
      });

      it('keeps the prefill after an edit is checked and shows it again after the edit is reverted', async () => {
        mockPreview.mockImplementation(async (_ids: number[], o?: Record<number, never>) => sentOverride(o));
        renderPanel();
        await screen.findByText('Ready');
        await userEvent.click(editToggle()!);
        fireEvent.change(screen.getByLabelText('Sponsor'), { target: { value: 'Acme Inc' } });
        await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], { 7: { sponsor: 'Acme Inc' } }, undefined));
        expect((screen.getByLabelText('Aliases') as HTMLInputElement).value).toBe('Acme Corp, ACME');
        fireEvent.change(screen.getByLabelText('Sponsor'), { target: { value: 'Acme' } });
        await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], undefined, undefined));
      });

      it('sends an empty alias list once every alias is cleared', async () => {
        mockPreview.mockImplementation(async (_ids: number[], o?: Record<number, never>) => sentOverride(o));
        renderPanel();
        await screen.findByText('Ready');
        await userEvent.click(editToggle()!);
        fireEvent.change(screen.getByLabelText('Aliases'), { target: { value: '' } });
        await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith([7], { 7: { sponsor_aliases: [] } }, undefined));
        const share = screen.getByRole('button', { name: 'Share to AdSieve' });
        await waitFor(() => expect((share as HTMLButtonElement).disabled).toBe(false));
        await userEvent.click(share);
        expect(mockSubmit).toHaveBeenCalledWith([{ id: 7, tier: 'network', overrides: { sponsor_aliases: [] } }]);
      });
    });

    it('omits the Share at section when only one tier is allowed and keeps the show tier note under SendList', async () => {
      mockPreview.mockResolvedValue(readyPreview({
        tiers: [{ id: 7, allowed: ['show'], narrowest: 'show' }],
        submissions: [submissionEntry(7, 'show', { ...body, tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' })],
      }));
      renderPanel();
      await screen.findByText('Ready');
      expect(screen.queryByRole('region', { name: 'Sharing tier' })).toBeNull();
      expect(screen.getByText('Sharing at the show tier names the show to the server.')).toBeDefined();
    });
  });
});
