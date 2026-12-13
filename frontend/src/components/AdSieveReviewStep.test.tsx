/** The review step: what will be sent, one confirm per pattern, the results and the cleanup pass. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AdSieveReviewStep, submissionResultView } from './AdSieveReviewStep';
import { AdSieveCleanupFirst } from './AdSieveCleanupFirst';
import { useReviewRefresh } from '../hooks/useReviewRefresh';
import { ApiError } from '../api/client';
import type { AdPattern, BundlePreview, SubmissionBody } from '../api/patterns';
import type { OutboxItem, SubmitOutcome } from '../api/community';
import { setLlmEnabled } from '../test/llmEnabled';
import { MARKUP, expectLiteralMarkup } from '../test/untrustedMarkup';
import { submissionEntry } from '../test/submission';

const mockSubmit = vi.fn();
const mockOutbox = vi.fn();
const mockRun = vi.fn();
const mockStatus = vi.fn();
const mockSuggestions = vi.fn();
const mockApprove = vi.fn();
const mockReject = vi.fn();
const mockUndo = vi.fn();
const mockGetPattern = vi.fn();
const mockPreview = vi.fn();
const mockSync = vi.fn();
const poll = vi.hoisted(() => ({ ms: 20 }));
const mockSystem = vi.fn();

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  previewExportBundle: (...args: unknown[]) => mockPreview(...args),
  getPattern: (...args: unknown[]) => mockGetPattern(...args),
}));

vi.mock('../hooks/useLlmEnabled', async () => (await import('../test/llmEnabled')).llmEnabledMock);
vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  get ADSIEVE_POLL_MS() { return poll.ms; },
  submitCommunityPatterns: (...a: unknown[]) => mockSubmit(...a),
  getCommunityOutbox: (...a: unknown[]) => mockOutbox(...a),
  getCommunitySyncStatus: (...a: unknown[]) => mockSync(...a),
}));
vi.mock('../api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/settings')>()),
  getSystemStatus: (...a: unknown[]) => mockSystem(...a),
}));
vi.mock('../api/patternCleanup', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patternCleanup')>()),
  runPatternCleanup: (...a: unknown[]) => mockRun(...a),
  getPatternCleanupStatus: (...a: unknown[]) => mockStatus(...a),
  getPatternCleanupSuggestions: (...a: unknown[]) => mockSuggestions(...a),
  approveCleanupSuggestion: (...a: unknown[]) => mockApprove(...a),
  rejectCleanupSuggestion: (...a: unknown[]) => mockReject(...a),
  undoCleanupSuggestion: (...a: unknown[]) => mockUndo(...a),
}));

const TEXT = 'This episode is brought to you by Acme. Go to acme.example slash show and use code SHOW.';
const body = (over: Partial<SubmissionBody> = {}): SubmissionBody => ({
  text_template: TEXT, sponsor: 'Acme', category: 'sponsor', source_language: 'en',
  tier: 'all', ...over,
});
const preview = (over: Partial<BundlePreview> = {}): BundlePreview => ({
  ready: [3], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 },
  warnings: [], rejected: [],
  tiers: [{ id: 3, allowed: ['show', 'all'], narrowest: 'all' }],
  submissions: [submissionEntry(3, 'all', body())],
  dedupe: [{ id: 3, band: 'new', communityId: null, similarity: null }],
  ...over,
});
const patterns = new Map<number, AdPattern>([[3, { id: 3, sponsor: 'Acme', source: 'local' } as AdPattern]]);

interface Over { client?: QueryClient; error?: string | null; overrides?: Record<number, { sponsor?: string; sponsor_aliases?: string[] }>; preview?: BundlePreview; onTier?: () => void; onTiers?: () => void; onOverride?: () => void; onRecheck?: () => Promise<boolean> | void; onOpenPattern?: () => void }

const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });

function renderStep(over: Over = {}) {
  const client = over.client ?? newClient();
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <AdSieveReviewStep
        preview={over.preview ?? preview()} patterns={patterns} overrides={over.overrides ?? {}} refreshing={false}
        error={over.error}
        onOverride={over.onOverride ?? vi.fn()} onTier={over.onTier ?? vi.fn()} onTiers={over.onTiers ?? vi.fn()} onRecheck={over.onRecheck ?? vi.fn()}
        onBack={vi.fn()} onClose={vi.fn()} onOpenPattern={over.onOpenPattern}
      />
    </QueryClientProvider>,
  );
}

const clients: QueryClient[] = [];

// A failing or timed-out test must not leave fake timers or mounted trees behind.
afterEach(() => {
  poll.ms = 20;
  vi.useRealTimers();
  cleanup();
  clients.splice(0).forEach((c) => c.clear());
});

beforeEach(() => {
  vi.clearAllMocks();
  setLlmEnabled(false);
  mockSync.mockResolvedValue({ consent: 'contribute', writesPaused: null });
  mockSystem.mockResolvedValue({ patternServer: null });
  mockSubmit.mockResolvedValue({ items: [{ id: 3, outboxId: 11, outcome: 'queued' }] });
  mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 3, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] });
});

describe('AdSieveReviewStep', () => {
  it('opens the editor with the sponsor and aliases of the body and reports an edited sponsor', async () => {
    const onOverride = vi.fn();
    renderStep({ preview: preview({ submissions: [submissionEntry(3, 'all', body({ sponsor_aliases: ['Acme Corp'] }))] }), onOverride });
    await userEvent.click(screen.getByRole('button', { name: 'Edit sponsor' }));
    expect((screen.getByLabelText('Sponsor') as HTMLInputElement).value).toBe('Acme');
    expect((screen.getByLabelText('Aliases') as HTMLInputElement).value).toBe('Acme Corp');
    await userEvent.type(screen.getByLabelText('Sponsor'), 's');
    expect(onOverride).toHaveBeenLastCalledWith(3, { sponsor: 'Acmes', sponsor_aliases: undefined });
  });

  describe('sponsor spelling suggestion', () => {
    const SPELLING = { code: 'sponsor_spelling', message: 'AdSieve lists this sponsor as Acme Co', suggestion: 'Acme Co' };
    const withSpelling = () => preview({ warnings: [{ id: 3, sponsor: 'Acme', warnings: [SPELLING] }], warning_count: 1 });

    it('shows the warning with a Use button that applies the override through the edit path', async () => {
      const onOverride = vi.fn();
      renderStep({ preview: withSpelling(), onOverride });
      expect(screen.getByText(/AdSieve lists this sponsor as Acme Co/)).toBeDefined();
      await userEvent.click(screen.getByRole('button', { name: 'Use Acme Co' }));
      expect(onOverride).toHaveBeenCalledWith(3, { sponsor: 'Acme Co' });
      expect((screen.getByLabelText('Sponsor') as HTMLInputElement).value).toBe('Acme');
    });

    it('keeps an alias override and drops the sponsor override when the suggestion is the base name', async () => {
      const onOverride = vi.fn();
      renderStep({
        preview: preview({ warnings: [{ id: 3, sponsor: 'Acme', warnings: [{ ...SPELLING, suggestion: 'Acme' }] }] }),
        overrides: { 3: { sponsor: 'Acme Co', sponsor_aliases: ['Acme Corp'] } }, onOverride,
      });
      await userEvent.click(screen.getByRole('button', { name: 'Use Acme' }));
      expect(onOverride).toHaveBeenCalledWith(3, { sponsor: undefined, sponsor_aliases: ['Acme Corp'] });
    });

    it('offers it on a new_sponsor warning too and labels the filter generically', () => {
      renderStep({ preview: preview({ warnings: [{ id: 3, sponsor: 'Acme', warnings: [
        { code: 'new_sponsor', message: 'new sponsor, check the spelling (AdSieve lists Acme Co)', suggestion: 'Acme Co' },
      ] }] }) });
      expect(screen.getByRole('button', { name: 'Use Acme Co' })).toBeDefined();
    });
  });

  it('shows the text, sponsor, category, language and tier that will be sent', () => {
    renderStep();
    const card = screen.getByRole('region', { name: 'Pattern 3' });
    expect(within(card).getByText(TEXT)).toBeDefined();
    for (const value of ['Acme', 'Sponsor', 'Language', 'en', 'Tier', 'All']) {
      expect(within(card).getAllByText(value).length).toBeGreaterThan(0);
    }
    expect(within(card).getByText('New to AdSieve')).toBeDefined();
  });

  it('shows variant text, duration, app version and the parent ID', () => {
    const parent = '0b6e5c1a-7d34-4f1e-9a52-3c8d1e6f7a40';
    renderStep({ preview: preview({ submissions: [submissionEntry(3, 'all', body({
      intro_variants: [TEXT], outro_variants: [MARKUP], avg_duration: 30,
      submitted_app_version: '2.104.1', variant_of: parent,
    }))] }) });
    expect(screen.getByText('Intro variants')).toBeDefined();
    expect(screen.getByText('Outro variants')).toBeDefined();
    for (const value of [MARKUP, '30 seconds', '2.104.1', parent]) expect(screen.getByText(value)).toBeDefined();
    expectLiteralMarkup();
  });

  it('requires confirmation again when the reviewed body changes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderStep({ client });
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    view.rerender(
      <QueryClientProvider client={client}>
        <AdSieveReviewStep
          preview={preview({ submissions: [submissionEntry(3, 'all', body({ text_template: MARKUP }))] })}
          patterns={patterns} overrides={{}} refreshing={false}
          onOverride={vi.fn()} onTier={vi.fn()} onTiers={vi.fn()} onRecheck={vi.fn()} onBack={vi.fn()} onClose={vi.fn()}
        />
      </QueryClientProvider>,
    );
    expect((screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole('status').textContent).toBe('This changed since you confirmed it. Check it again.');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    expect(screen.queryByText('This changed since you confirmed it. Check it again.')).toBeNull();
  });

  it('blocks sending after a failed preview refresh', () => {
    renderStep({ error: 'Check failed' });
    expect((screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('limits each send to the API batch size', async () => {
    const ids = Array.from({ length: 51 }, (_, i) => i + 3);
    renderStep({ preview: preview({
      ready: ids, ready_count: ids.length,
      submissions: ids.map((id) => submissionEntry(id, 'all', body())),
    }) });
    const boxes = screen.getAllByRole('checkbox', { name: 'Send this pattern to AdSieve' });
    for (const box of boxes.slice(0, 50)) await userEvent.click(box);
    expect((boxes[50] as HTMLInputElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Send 50 patterns' }));
    expect(mockSubmit.mock.calls[0][0]).toHaveLength(50);
  });

  it('explains a rate limit and keeps Send on, since sends wait in the queue', async () => {
    mockSystem.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T12:00:00Z' } });
    renderStep();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    expect(await screen.findByText(/Patterns sent now wait in the send queue until the limit resets\./)).toBeDefined();
    expect(screen.getByRole('button', { name: 'Retry now' })).toBeDefined();
    expect((screen.getByRole('button', { name: 'Send 1 pattern' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('says how many sends are queued and when they go out, with Retry now still there', async () => {
    mockSystem.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T12:00:00Z' } });
    mockSubmit.mockResolvedValue({
      items: [{ id: 3, outboxId: 11, outcome: 'queued' }, { id: 4, outboxId: null, outcome: 'refused', reasons: ['Too short.'] }],
      held: { count: 1, until: '2999-01-01T12:00:00Z' },
    });
    mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 3, status: 'pending', result: null, lastError: 'rate_limited', nextAttemptAt: '2999-01-01T12:00:00Z' }] });
    renderStep({ preview: preview({
      ready: [3, 4], ready_count: 2,
      tiers: [{ id: 3, allowed: ['show', 'all'], narrowest: 'all' }, { id: 4, allowed: ['show', 'all'], narrowest: 'all' }],
      submissions: [submissionEntry(3, 'all', body()), submissionEntry(4, 'all', body())],
      dedupe: [{ id: 3, band: 'new', communityId: null, similarity: null }, { id: 4, band: 'new', communityId: null, similarity: null }],
    }) });
    for (const box of screen.getAllByRole('checkbox', { name: 'Send this pattern to AdSieve' })) await userEvent.click(box);
    await userEvent.click(screen.getByRole('button', { name: 'Send 2 patterns' }));
    expect(await screen.findByText(/^1 pattern waiting in the send queue\. It goes out after /)).toBeDefined();
    expect(screen.queryByText('Sent to AdSieve. Results appear here as they arrive.')).toBeNull();
    expect(screen.getByRole('button', { name: 'Retry now' })).toBeDefined();
    expect(screen.getByText('Too short.')).toBeDefined();
  });

  it('uses the normal sent text when no hold was active', async () => {
    mockSubmit.mockResolvedValue({ items: [{ id: 3, outboxId: 11, outcome: 'queued' }], held: null });
    renderStep();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await userEvent.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(await screen.findByText(/^Sent to AdSieve\./)).toBeDefined();
    expect(screen.queryByText(/waiting in the send queue/)).toBeNull();
  });

  it('explains a version pause and a rate limit and keeps Send off', async () => {
    mockSync.mockResolvedValue({ consent: 'contribute', writesPaused: { reason: 'version', server: '2', pinned: '1' } });
    mockSystem.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T12:00:00Z' } });
    renderStep();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    expect(await screen.findByText(/Submitting and voting are paused/)).toBeDefined();
    expect(await screen.findByText(/AdSieve is rate limiting this instance/)).toBeDefined();
    expect((screen.getByRole('button', { name: 'Send 1 pattern' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('sends nothing until a pattern is confirmed', async () => {
    const user = userEvent.setup();
    renderStep();
    const send = screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(mockSubmit).toHaveBeenCalledWith([{ id: 3, tier: 'all' }]);
  });

  it('sends a sponsor edit as an override', async () => {
    const user = userEvent.setup();
    renderStep({ overrides: { 3: { sponsor: 'Acme Inc' } } });
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(mockSubmit).toHaveBeenCalledWith([{ id: 3, tier: 'all', overrides: { sponsor: 'Acme Inc' } }]);
  });

  it('offers the allowed tiers and reports a change', async () => {
    const onTier = vi.fn();
    renderStep({ onTier });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share pattern 3 at' }), 'show');
    expect(onTier).toHaveBeenCalledWith(3, 'show');
  });

  it('names the show to the server at show level', () => {
    renderStep({ preview: preview({ submissions: [submissionEntry(3, 'show', body({ tier: 'show', show_guid: '3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53' }))] }) });
    expect(screen.getByText(/names the show to the server/)).toBeDefined();
    expect(screen.getByText('Show ID').nextElementSibling?.textContent).toMatch(/^3b6f0c1e/);
  });

  it('labels an edited AdSieve pattern, fixes its tier and hides the sponsor edit', async () => {
    const onOpenPattern = vi.fn();
    renderStep({
      onOpenPattern,
      preview: preview({
        tiers: [{ id: 3, allowed: ['all'], narrowest: 'all', variantOf: '0b6e5c1a-7d34-4f1e-9a52-3c8d1e6f7a40' }],
        submissions: [submissionEntry(3, 'all', body({ variant_of: '0b6e5c1a-7d34-4f1e-9a52-3c8d1e6f7a40' }))],
      }),
    });
    expect(screen.getByText(/Your edit of an AdSieve pattern, sent as a variant/)).toBeDefined();
    expect(screen.getByText('Variant of the original')).toBeDefined();
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.queryByRole('button', { name: /Edit sponsor/ })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'View the original' }));
    expect(onOpenPattern).toHaveBeenCalled();
  });

  it('explains a duplicate and lists the warnings', () => {
    renderStep({
      preview: preview({
        dedupe: [{ id: 3, band: 'duplicate', communityId: 'x', similarity: 0.97 }],
        warnings: [{ id: 3, sponsor: 'Acme', warnings: [{ code: 'other', message: 'check the sponsor' }] }],
      }),
    });
    expect(screen.getByText('Already in AdSieve, counts as an upvote')).toBeDefined();
    expect(screen.getByText('check the sponsor')).toBeDefined();
  });

  const matched = { id: 3, band: 'duplicate' as const, communityId: 'cid-1', similarity: 0.973 };

  it('names the AdSieve pattern a duplicate matched, with its text and similarity', async () => {
    const synced = { id: 40, sponsor: 'Acme', source: 'community', community_id: 'cid-1' } as AdPattern;
    mockGetPattern.mockResolvedValue(synced);
    const onOpenPattern = vi.fn();
    const excerpt = `${'Intro words. '.repeat(8).trim()}...`;
    renderStep({
      preview: preview({ dedupe: [{ ...matched, matchPatternId: 40, matchSponsor: 'Acme', matchExcerpt: excerpt }] }), onOpenPattern,
    });
    const match = await screen.findByTestId('dedupe-match');
    expect(match.textContent).toContain('Matches Acme, 97% similar');
    expect(match.textContent).toContain(`"${excerpt}"`);
    expect(screen.getByText('Your pattern')).toBeDefined();
    await userEvent.click(within(match).getByRole('button', { name: 'View pattern' }));
    await waitFor(() => expect(onOpenPattern).toHaveBeenCalledWith(synced));
    expect(mockGetPattern).toHaveBeenCalledWith(40);
  });

  it('shows the AdSieve id in a code span for a variant with no matched row details', async () => {
    renderStep({ preview: preview({ dedupe: [{ ...matched, band: 'variant', communityId: 'cid-2', similarity: 0.8 }] }), onOpenPattern: vi.fn() });
    const match = await screen.findByTestId('dedupe-match');
    expect(within(match).getByText('cid-2').tagName).toBe('CODE');
    expect(match.textContent).toContain('80% similar');
    expect(within(match).queryByRole('button')).toBeNull();
  });

  async function sendWithResult(result: Record<string, unknown>) {
    mockOutbox.mockResolvedValue({ items: [{
      id: 11, kind: 'submit', patternId: 3, status: 'done', lastError: null, nextAttemptAt: null, result,
    }] });
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
  }

  it('lists the variants AdSieve dropped with plain reasons', async () => {
    await sendWithResult({ result: 'created', dropped_variants: [
      { side: 'intro', index: 0, reason: 'too_short' }, { side: 'outro', index: 2, reason: 'duplicate' },
      { side: 'outro', index: 0, reason: 'no_overlap' }, { side: 'intro', index: 1, reason: 'no_words' },
      { side: 'intro', index: 2, reason: 'too_few_words' },
    ] });
    const dropped = await screen.findByTestId('dropped-variants');
    expect(within(dropped).getByText('5 variants not kept by AdSieve')).toBeDefined();
    expect(within(dropped).getByText('Intro variant 1: It is too short to match on.')).toBeDefined();
    expect(within(dropped).getByText('Outro variant 3: It is an exact copy of another variant.')).toBeDefined();
    expect(within(dropped).getByText('Outro variant 1: It shares no words with the pattern text.')).toBeDefined();
    expect(within(dropped).getByText('Intro variant 2: It has no words.')).toBeDefined();
    expect(within(dropped).getByText('Intro variant 3: It has too few words.')).toBeDefined();
  });

  it('shows no dropped variants block when the list is empty', async () => {
    await sendWithResult({ result: 'created', dropped_variants: [] });
    expect(await screen.findByText('Published')).toBeDefined();
    expect(screen.queryByTestId('dropped-variants')).toBeNull();
  });

  it('shows the result per pattern once it arrives', async () => {
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(await screen.findByText('Published')).toBeDefined();
    expect(mockOutbox).toHaveBeenCalledWith([11]);
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('refreshes the pattern lists, counts and System health on submit and again when the last row settles', async () => {
    mockOutbox.mockResolvedValueOnce({ items: [{ id: 11, kind: 'submit', patternId: 3, status: 'pending', result: null, lastError: null, nextAttemptAt: null }] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const spy = vi.spyOn(client, 'invalidateQueries');
    const user = userEvent.setup();
    renderStep({ client });
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    const count = (key: string) => spy.mock.calls.filter((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0] === key).length;
    await waitFor(() => expect(count('patterns')).toBe(1));
    for (const key of ['patternStats', 'status', 'communitySync', 'communitySyncStatus']) expect(count(key)).toBeGreaterThanOrEqual(1);
    expect(await screen.findByText('Published')).toBeDefined();
    await waitFor(() => expect(count('patterns')).toBe(2));
    expect(count('status')).toBe(2);
  });

  it('stops polling and says so when the results cannot be read', async () => {
    mockOutbox.mockRejectedValue(new Error('down'));
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect((await screen.findByText('Could not check the results. They are still sent in the background.')).getAttribute('role')).toBe('alert');
    const calls = mockOutbox.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect(mockOutbox.mock.calls.length).toBe(calls);
    expect(calls).toBe(3);
  });

  it('says the rest are sent in the background when polling reaches its limit with rows still waiting', async () => {
    mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 3, status: 'pending', result: null, lastError: null, nextAttemptAt: null }] });
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(await screen.findByText('Still waiting. The rest are sent in the background, and System health shows how many wait.', {}, { timeout: 4000 })).toBeDefined();
    expect(screen.queryByText(/Results appear here/)).toBeNull();
    const calls = mockOutbox.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(mockOutbox.mock.calls.length).toBe(calls);
  });

  it('shows a failed re-check above the list', () => {
    renderStep({ error: 'Check failed' });
    expect(screen.getByRole('alert').textContent).toBe('Check failed');
  });

  it('shows a rejection with the server reasons', async () => {
    mockOutbox.mockResolvedValue({ items: [{ id: 11, kind: 'submit', patternId: 3, status: 'failed', lastError: 'rejected',
      result: { reasons: [{ code: 'text_length', message: 'The text is too short' }] }, nextAttemptAt: null }] });
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect(await screen.findByText('Rejected')).toBeDefined();
    expect(screen.getByText('The text is too short')).toBeDefined();
  });

  it('shows a failed send and keeps the confirmations', async () => {
    mockSubmit.mockRejectedValue(new Error('Submitting needs Receive and contribute in Settings.'));
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await user.click(screen.getByRole('button', { name: 'Send 1 pattern' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/needs Receive and contribute/);
  });

  it('shows pattern text and sponsor as literal text', () => {
    renderStep({ preview: preview({ submissions: [submissionEntry(3, 'all', body({ text_template: `${TEXT} ${MARKUP}`, sponsor: `Acme ${MARKUP}` }))] }) });
    expectLiteralMarkup();
  });
});

describe('submissionResultView', () => {
  const queued: SubmitOutcome = { id: 3, outboxId: 11, outcome: 'queued' };
  const row = (over: Partial<OutboxItem>): OutboxItem => ({
    id: 11, kind: 'submit', patternId: 3, status: 'done', result: null, lastError: null, nextAttemptAt: null, ...over,
  });

  it.each([
    [{ status: 'done', result: { result: 'created' } }, 'Published'],
    [{ status: 'done', result: { result: 'variant' } }, 'Variant published'],
    [{ status: 'done', result: { result: 'duplicate' } }, 'Counted as an upvote'],
    [{ status: 'done', result: { result: 'ok', rechecked: 'duplicate' } }, 'Counted as an upvote'],
    [{ status: 'pending', lastError: 'rate_limited' }, 'Queued'],
    [{ status: 'pending', lastError: 'unavailable' }, 'Queued'],
    [{ status: 'failed', result: { reasons: [{ code: 'variant_link', message: 'gone' }] } }, 'Rejected'],
  ] as const)('maps %j to %s', (item, label) => {
    expect(submissionResultView(queued, row(item as Partial<OutboxItem>)).label).toBe(label);
  });

  it('says why a rate limit holds a pattern', () => {
    expect(submissionResultView(queued, row({ status: 'pending', lastError: 'rate_limited' })).detail?.[0]).toMatch(/rate limiting/);
  });

  it('maps the immediate outcomes', () => {
    expect(submissionResultView({ id: 3, outboxId: null, outcome: 'confirmed_existing' }, undefined).label).toBe('Counted as an upvote');
    const refused = submissionResultView({ id: 3, outboxId: null, outcome: 'refused', reasons: ['Too close.'] }, undefined);
    expect(refused.label).toBe('Not sent');
    expect(refused.detail).toEqual(['Too close.']);
  });
});

describe('cleanup first', () => {
  beforeEach(() => {
    setLlmEnabled(true);
    mockRun.mockResolvedValue({ runId: 5 });
    mockStatus.mockResolvedValue({ inProgress: false, lastSummary: { status: 'completed', error: null } });
    mockSuggestions.mockResolvedValue([]);
  });

  it('is hidden without a chat provider', () => {
    setLlmEnabled(false);
    renderStep();
    expect(screen.queryByRole('button', { name: 'Review with cleanup first' })).toBeNull();
  });

  const manyIds = (n: number) => Array.from({ length: n }, (_, i) => i + 3);
  const manyPreview = (n: number) => preview({
    ready: manyIds(n), ready_count: n,
    submissions: manyIds(n).map((id) => submissionEntry(id, 'all', body())),
  });
  const selection = (over: Record<string, unknown> = {}) => ({
    state: 'running', reason: null, error: null, totalPatterns: 240, patternsDone: 73, totalBatches: 5, batchesDone: 1,
    currentBatch: 2, currentRunId: 6, runIds: [5, 6], startedAt: '2026-12-01T00:00:00Z', finishedAt: null, ...over,
  });
  const startCleanup = () => userEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));

  it('starts cleanup for more than 50 patterns and says nothing about a 50 limit', async () => {
    mockRun.mockResolvedValue({ runId: 5, batches: 2 });
    renderStep({ preview: manyPreview(60) });
    expect((screen.getByRole('button', { name: 'Review with cleanup first' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText(/Go back and select up to/)).toBeNull();
    await startCleanup();
    expect(mockRun).toHaveBeenCalledWith(false, manyIds(60));
  });

  it('disables cleanup above 1000 patterns with a short reason', () => {
    renderStep({ preview: manyPreview(1001) });
    expect((screen.getByRole('button', { name: 'Review with cleanup first' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('Cleanup reviews up to 1000 patterns. Go back and select fewer.')).toBeDefined();
  });

  it('shows batch progress while a selection runs and stops polling when it finishes', async () => {
    mockRun.mockResolvedValue({ runId: 5, batches: 5 });
    mockStatus.mockResolvedValue({ inProgress: true, selection: selection(), lastSummary: null });
    renderStep({ preview: manyPreview(60) });
    await startCleanup();
    expect(await screen.findByText('Batch 2 of 5, 73 of 240 patterns')).toBeDefined();
    mockStatus.mockResolvedValue({
      inProgress: false, lastSummary: { status: 'completed', error: null },
      selection: selection({ state: 'finished', patternsDone: 240, batchesDone: 5, currentBatch: 5 }),
    });
    expect(await screen.findByText('No changes suggested for these patterns.')).toBeDefined();
    expect(screen.queryByText(/Batch \d of/)).toBeNull();
  });

  it.each([
    ['run_failed', 'Provider returned an error.', 'Provider returned an error.'],
    ['lock_timeout', null, 'Another cleanup run was in the way.'],
    ['llm_disabled', null, 'The LLM provider was set to None.'],
    ['interrupted', null, 'The server restarted.'],
    ['error', null, 'An unexpected error stopped it.'],
  ])('says why a stopped selection stopped (%s) and keeps the earlier suggestions', async (reason, error, text) => {
    mockRun.mockResolvedValue({ runId: 5, batches: 5 });
    mockStatus.mockResolvedValue({
      inProgress: false, lastSummary: { status: 'failed', error: 'x' },
      selection: selection({ state: 'stopped', reason, error, patternsDone: 100, batchesDone: 2 }),
    });
    mockSuggestions.mockResolvedValue([{
      id: 9, runId: 5, patternId: 3, kind: 'trim', status: 'pending', confidence: 0.9, reasons: [],
      payload: { text: 'Trimmed text' }, before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null,
      createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    }]);
    renderStep({ preview: manyPreview(60) });
    await startCleanup();
    expect((await screen.findByRole('alert')).textContent).toBe(`Cleanup stopped. ${text} What was cleaned before is kept.`);
    expect(await screen.findByTestId('cleanup-suggestion-9')).toBeDefined();
    expect(screen.queryByText('No changes suggested for these patterns.')).toBeNull();
  });

  it('picks a running selection up again after a reload', async () => {
    mockStatus.mockResolvedValue({ inProgress: true, selection: selection(), lastSummary: null });
    renderStep({ preview: manyPreview(60) });
    expect(await screen.findByText('Batch 2 of 5, 73 of 240 patterns')).toBeDefined();
    expect(mockRun).not.toHaveBeenCalled();
    expect((screen.getByRole('button', { name: /^Send/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('ignores a stale stopped selection from an earlier run', async () => {
    mockRun.mockResolvedValue({ runId: 50 });
    mockStatus.mockResolvedValue({
      inProgress: false, lastSummary: { status: 'completed', error: null },
      selection: selection({ state: 'stopped', reason: 'interrupted', runIds: [5, 6] }),
    });
    renderStep();
    await startCleanup();
    expect(await screen.findByText('No changes suggested for these patterns.')).toBeDefined();
    expect(screen.queryByText(/Cleanup stopped/)).toBeNull();
  });

  it('starts a run for the shown ids, lists suggestions and checks again after a decision', async () => {
    mockSuggestions.mockResolvedValue([{
      id: 9, runId: 5, patternId: 3, kind: 'trim', status: 'pending', confidence: 0.9, reasons: ['Cut the lead-in'],
      payload: { text: 'Trimmed text' }, before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null,
      createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    }, {
      id: 10, runId: 5, patternId: 99, kind: 'trim', status: 'pending', confidence: 0.9, reasons: [],
      payload: { text: 'x' }, before: null, applied: null, createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    }]);
    mockApprove.mockResolvedValue({});
    const onRecheck = vi.fn();
    const user = userEvent.setup();
    renderStep({ onRecheck });
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    expect(mockRun).toHaveBeenCalledWith(false, [3]);
    expect(await screen.findByTestId('cleanup-suggestion-9')).toBeDefined();
    expect(screen.queryByTestId('cleanup-suggestion-10')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(mockApprove).toHaveBeenCalledWith(9));
    await user.click(screen.getByRole('button', { name: 'Check again with the new text' }));
    expect(onRecheck).toHaveBeenCalled();
  });

  it('undoes an approved suggestion and checks again afterwards', async () => {
    const suggestion = {
      id: 9, runId: 5, patternId: 3, kind: 'trim', status: 'pending', confidence: 0.9, reasons: ['Cut the lead-in'],
      payload: { text: 'Trimmed text' }, before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null,
      createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    };
    mockSuggestions.mockResolvedValueOnce([suggestion]).mockResolvedValue([]);
    mockApprove.mockResolvedValue({ ...suggestion, status: 'approved' });
    mockUndo.mockResolvedValue({ ...suggestion, status: 'undone' });
    const onRecheck = vi.fn();
    const user = userEvent.setup();
    renderStep({ onRecheck });
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    await screen.findByTestId('cleanup-suggestion-9');
    await user.click(screen.getByRole('button', { name: 'Approve' }));
    await user.click(await screen.findByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(mockUndo).toHaveBeenCalledWith(9));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull());
    expect(screen.getByTestId('cleanup-suggestion-9').textContent).toContain('Undone');
    await user.click(screen.getByRole('button', { name: 'Check again with the new text' }));
    expect(onRecheck).toHaveBeenCalledTimes(1);
  });

  it('shows the decided message and no list once every suggestion is rejected', async () => {
    const suggestion = {
      id: 9, runId: 5, patternId: 3, kind: 'trim', status: 'pending', confidence: 0.9, reasons: ['Cut the lead-in'],
      payload: { text: 'Trimmed text' }, before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null,
      createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    };
    mockSuggestions.mockResolvedValueOnce([suggestion]).mockResolvedValue([]);
    mockReject.mockResolvedValue({ ...suggestion, status: 'rejected' });
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    await screen.findByTestId('cleanup-suggestion-9');
    await user.click(screen.getByRole('button', { name: 'Reject' }));
    expect(await screen.findByText('Suggestions decided.')).toBeDefined();
    expect(screen.queryByRole('list')).toBeNull();
    expect(screen.queryByTestId('cleanup-suggestion-9')).toBeNull();
    expect(screen.getByRole('button', { name: 'Check again with the new text' })).toBeDefined();
  });

  it('blocks submission until cleanup changes have been checked again', async () => {
    renderStep();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
    await userEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    const again = await screen.findByRole('button', { name: 'Check again with the new text' });
    expect((screen.getByRole('button', { name: 'Send 1 pattern' }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(again);
    expect((screen.getByRole('button', { name: 'Send 1 pattern' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('looks beyond the first page for suggestions on the selected patterns', async () => {
    const suggestion = {
      id: 9, runId: 5, patternId: 3, kind: 'trim', status: 'pending', confidence: 0.9,
      reasons: ['Cut the lead-in'], payload: { text: 'Trimmed text' },
      before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null,
      createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
    };
    mockSuggestions.mockResolvedValueOnce(Array.from({ length: 200 }, (_, i) => ({
      ...suggestion, id: 210 - i, patternId: 99,
    }))).mockResolvedValueOnce([suggestion]);
    renderStep();
    await userEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    expect(await screen.findByTestId('cleanup-suggestion-9')).toBeDefined();
    expect(mockSuggestions).toHaveBeenNthCalledWith(2, { status: 'pending', limit: 200, beforeId: 11 });
  });

  it('keeps Check again available when the re-check fails', async () => {
    const onRecheck = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const user = userEvent.setup();
    renderStep({ onRecheck });
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    const again = await screen.findByRole('button', { name: 'Check again with the new text' });
    await user.click(again);
    await waitFor(() => expect(onRecheck).toHaveBeenCalledTimes(1));
    await user.click(await screen.findByRole('button', { name: 'Check again with the new text' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Check again with the new text' })).toBeNull());
    expect(screen.getByRole('button', { name: 'Review with cleanup first' })).toBeDefined();
  });

  it('reads a second run as running until its own status arrives', async () => {
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    await user.click(await screen.findByRole('button', { name: 'Check again with the new text' }));
    let release: (value: unknown) => void = () => undefined;
    mockStatus.mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    await waitFor(() => expect(mockRun).toHaveBeenCalledTimes(2));
    expect(screen.getByText('Reviewing with your cleanup model')).toBeDefined();
    expect(screen.queryByText('No changes suggested for these patterns.')).toBeNull();
    release({ inProgress: false, lastSummary: { status: 'completed', error: null } });
    expect(await screen.findByText('No changes suggested for these patterns.')).toBeDefined();
  });

  describe('lock release', () => {
    const sendDisabled = () => (screen.getByRole('button', { name: /^Send/ }) as HTMLButtonElement).disabled;

    it('frees the review step with a message when the run never finishes', async () => {
      vi.useFakeTimers();
      poll.ms = 30_000; // few poll ticks across the 10 minute run limit, so speed does not matter
      mockStatus.mockResolvedValue({ inProgress: true, lastSummary: null });
      renderStep();
      fireEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(screen.getByText('Reviewing with your cleanup model')).toBeDefined();
      expect(sendDisabled()).toBe(true);
      await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60 * 1000 + 100); });
      expect(screen.getByRole('alert').textContent).toBe('Cleanup did not finish. You can send without it or try again.');
      expect(sendDisabled()).toBe(false);
      expect(screen.getByRole('button', { name: 'Review with cleanup first' })).toBeDefined();
    });

    const MIN = 60 * 1000;
    const runStatus = (patternsDone: number, id = 5) => ({ inProgress: true, lastSummary: null, run: { id, patternsDone }, selection: null });
    const startWatching = async () => {
      vi.useFakeTimers();
      poll.ms = 30_000;
      renderStep();
      fireEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    };
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

    it('does not give up after a paused tab when the next poll shows progress', async () => {
      mockStatus.mockResolvedValue(runStatus(2));
      await startWatching();
      await advance(30_000);
      // The client was suspended for longer than the limit; no poll ran meanwhile.
      vi.setSystemTime(Date.now() + 15 * MIN);
      await advance(0);
      // Progress keeps moving past the 10 minutes a wall-clock timer would have counted from the start.
      let done = 9;
      mockStatus.mockImplementation(async () => runStatus(done++));
      await advance(11 * MIN);
      expect(screen.queryByRole('alert')).toBeNull();
      expect(sendDisabled()).toBe(true);
      expect(screen.getByText(/^Reviewing with your cleanup model, \d+ of 1 patterns$/)).toBeDefined();
    });

    it('gives up on a run whose progress stays put across polls for the whole limit', async () => {
      mockStatus.mockResolvedValue(runStatus(2));
      await startWatching();
      await advance(9 * MIN);
      expect(screen.queryByRole('alert')).toBeNull();
      await advance(2 * MIN);
      expect(screen.getByRole('alert').textContent).toBe('Cleanup did not finish. You can send without it or try again.');
      expect(sendDisabled()).toBe(false);
    });

    it('keeps waiting on a single run past ten minutes while its progress moves', async () => {
      let done = 0;
      mockStatus.mockImplementation(async () => runStatus(done++ >> 3));
      await startWatching();
      await advance(25 * MIN);
      expect(screen.queryByRole('alert')).toBeNull();
      expect(sendDisabled()).toBe(true);
    });

    it('watches its own run again when a restart is refused after a give-up', async () => {
      mockStatus.mockResolvedValue(runStatus(2));
      await startWatching();
      await advance(11 * MIN);
      expect(sendDisabled()).toBe(false);
      mockRun.mockRejectedValue(new ApiError('cleanup_in_progress', 409));
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await advance(100);
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.getByText('Reviewing with your cleanup model, 2 of 1 patterns')).toBeDefined();
      expect(sendDisabled()).toBe(true);
    });

    it('does not attach to a run it cannot tie to its own', async () => {
      mockStatus.mockResolvedValue(runStatus(2));
      await startWatching();
      await advance(11 * MIN);
      mockStatus.mockResolvedValue(runStatus(2, 77));
      mockRun.mockRejectedValue(new ApiError('cleanup_in_progress', 409));
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await advance(0);
      expect(screen.getByRole('alert').textContent).toContain('A cleanup run is still in progress');
      expect(sendDisabled()).toBe(false);
    });

    it('counts failed polls one by one and a success resets the count', async () => {
      vi.useFakeTimers();
      const down = new Error('down');
      const running = { inProgress: true, lastSummary: null };
      // The first call is the mount probe for a selection that is already running.
      mockStatus.mockResolvedValueOnce({ inProgress: false, selection: null })
        .mockRejectedValueOnce(down).mockRejectedValueOnce(down).mockResolvedValueOnce(running)
        .mockRejectedValueOnce(down).mockRejectedValueOnce(down).mockRejectedValue(down);
      renderStep({ client: new QueryClient({ defaultOptions: { queries: { retry: 1, retryDelay: 1 } } }) });
      fireEvent.click(screen.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }));
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      const polls = async (n: number) => {
        for (let i = 0; i < n; i += 1) await act(async () => { await vi.advanceTimersByTimeAsync(20); });
      };
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(mockStatus).toHaveBeenCalledTimes(2);
      await polls(1);
      expect(mockStatus).toHaveBeenCalledTimes(3);
      expect(sendDisabled()).toBe(true);
      await polls(3);
      expect(mockStatus).toHaveBeenCalledTimes(6);
      expect(sendDisabled()).toBe(true);
      await polls(1);
      expect(screen.getByRole('alert').textContent)
        .toBe('Could not check the cleanup run. You can send without it or try again.');
      expect(mockStatus).toHaveBeenCalledTimes(7);
      expect(sendDisabled()).toBe(false);
    });

    it('does not report a pending change after the panel unmounts mid poll', async () => {
      let fail!: (e: Error) => void;
      mockStatus.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
      const onPendingChange = vi.fn();
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const view = render(
        <QueryClientProvider client={client}>
          <AdSieveCleanupFirst ids={[3]} onDone={vi.fn()} onPendingChange={onPendingChange} disabled={false} />
        </QueryClientProvider>,
      );
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await waitFor(() => expect(mockStatus).toHaveBeenCalled());
      view.unmount();
      const calls = onPendingChange.mock.calls.length;
      await act(async () => fail(new Error('down')));
      expect(onPendingChange.mock.calls.length).toBe(calls);
    });

    it('frees the review step when the panel goes away mid run', async () => {
      mockStatus.mockResolvedValue({ inProgress: true, lastSummary: null });
      const onPendingChange = vi.fn();
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const view = render(
        <QueryClientProvider client={client}>
          <AdSieveCleanupFirst ids={[3]} onDone={vi.fn()} onPendingChange={onPendingChange} disabled={false} />
        </QueryClientProvider>,
      );
      fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
      await waitFor(() => expect(onPendingChange).toHaveBeenCalledWith(true));
      view.unmount();
      expect(onPendingChange).toHaveBeenLastCalledWith(false);
    });
  });

  it('says so when nothing is suggested', async () => {
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    expect(await screen.findByText('No changes suggested for these patterns.')).toBeDefined();
  });

  it('says a run is still in progress and keeps sending available when the server refuses a second run', async () => {
    mockRun.mockRejectedValue(new ApiError('cleanup_in_progress', 409));
    const onPendingChange = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AdSieveCleanupFirst ids={[3]} onDone={vi.fn()} onPendingChange={onPendingChange} disabled={false} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    expect((await screen.findByRole('alert')).textContent)
      .toBe('A cleanup run is still in progress. Wait for it to finish or send without it.');
    expect(onPendingChange).toHaveBeenLastCalledWith(false);
    // Only the mount probe; the refused run is not polled.
    expect(mockStatus).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Review with cleanup first' })).toBeDefined();
  });

  it('shows why the run could not start', async () => {
    mockRun.mockRejectedValue(new Error('Pattern cleanup is unavailable'));
    const user = userEvent.setup();
    renderStep();
    await user.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/unavailable/);
  });
});

describe('AdSieveReviewStep bulk bar', () => {
  type Tier = 'all' | 'show' | 'network';
  // id, current tier, allowed tiers
  const mixed = (rows: Array<[number, Tier, Tier[]]>) => preview({
    ready: rows.map((r) => r[0]), ready_count: rows.length,
    tiers: rows.map(([id, , allowed]) => ({ id, allowed, narrowest: allowed[0] })),
    submissions: rows.map(([id, tier]) => submissionEntry(id, tier, body({ tier }))),
    dedupe: rows.map(([id]) => ({ id, band: 'new' as const, communityId: null, similarity: null })),
  });
  const rows: Array<[number, Tier, Tier[]]> = [
    [1, 'all', ['show', 'all']], [2, 'all', ['all']], [3, 'show', ['show', 'all']], [4, 'show', ['show']],
  ];
  const cards = () => screen.queryAllByRole('region', { name: /^Pattern \d+$/ }).map((c) => c.getAttribute('aria-label'));
  const checked = () => screen.getAllByRole('checkbox', { name: 'Send this pattern to AdSieve' }) as HTMLInputElement[];

  it('is absent for a single pattern', () => {
    renderStep();
    expect(screen.queryByRole('group', { name: 'Bulk actions' })).toBeNull();
  });

  it('filters by current tier and keeps hidden confirmations', async () => {
    renderStep({ preview: mixed(rows) });
    await userEvent.click(checked()[0]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'show');
    expect(cards()).toEqual(['Pattern 3', 'Pattern 4']);
    expect(screen.getByRole('button', { name: 'Select all Show' })).toBeDefined();
    expect(screen.getByRole('combobox', { name: 'Share all Show at' })).toBeDefined();
    expect(screen.getByRole('button', { name: 'Send 1 pattern' })).toBeDefined();
    expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
  });

  it('selects shown only up to the batch limit and says so, then clears', async () => {
    const many = Array.from({ length: 52 }, (_, i): [number, Tier, Tier[]] => [i + 1, 'all', ['all']]);
    renderStep({ preview: mixed(many) });
    await userEvent.click(screen.getByRole('button', { name: 'Select first 50' }));
    expect(screen.getByRole('button', { name: 'Send 50 patterns' })).toBeDefined();
    expect(screen.getByLabelText('50 of 50 selected')).toBeDefined();
    expect(screen.getByRole('status').textContent).toBe('Selected the first 50. Send them, then come back for the rest.');
    expect((screen.getByRole('button', { name: 'Select all' }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    expect(checked().some((box) => box.checked)).toBe(false);
    expect((screen.getByRole('button', { name: 'Clear selection' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('hides the select-all note on a filter change and on a single toggle', async () => {
    const many = [
      ...Array.from({ length: 51 }, (_, i): [number, Tier, Tier[]] => [i + 1, 'all', ['all']]),
      [52, 'show', ['show']] as [number, Tier, Tier[]],
    ];
    renderStep({ preview: mixed(many) });
    const note = 'Selected the first 50. Send them, then come back for the rest.';
    await userEvent.click(screen.getByRole('button', { name: 'Select first 50' }));
    expect(screen.getByRole('status').textContent).toBe(note);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'show');
    expect(screen.queryByRole('status')).toBeNull();
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), '');
    await userEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    await userEvent.click(screen.getByRole('button', { name: 'Select first 50' }));
    expect(screen.getByRole('status').textContent).toBe(note);
    await userEvent.click(checked()[0]);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('words the select-all note by what was added when some were already selected', async () => {
    const many = Array.from({ length: 60 }, (_, i): [number, Tier, Tier[]] => [i + 1, 'all', ['all']]);
    renderStep({ preview: mixed(many) });
    for (const box of checked().slice(0, 10)) await userEvent.click(box);
    await userEvent.click(screen.getByRole('button', { name: 'Select first 40' }));
    expect(screen.getByRole('status').textContent).toBe('Selected 40 more, which reaches the limit of 50. Send them, then come back for the rest.');
  });

  it('clears only the shown tier when a filter is active', async () => {
    renderStep({ preview: mixed(rows) });
    await userEvent.click(checked()[0]);
    await userEvent.click(checked()[2]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Clear Show selection' }));
    expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
    expect((screen.getByRole('button', { name: 'Clear Show selection' }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), '');
    await userEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    expect(screen.getByLabelText('0 of 4 selected')).toBeDefined();
  });

  it('cannot apply a bulk tier that the new filter does not offer', async () => {
    const onTiers = vi.fn();
    renderStep({ preview: mixed([[1, 'all', ['all', 'show']], [2, 'show', ['show', 'network']]]), onTiers });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'all');
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'show');
    expect((screen.getByRole('combobox', { name: 'Share all Show at' }) as HTMLSelectElement).value).toBe('');
    expect((screen.getByRole('button', { name: 'Apply' }) as HTMLButtonElement).disabled).toBe(true);
    expect(onTiers).not.toHaveBeenCalled();
  });

  it('applies a bulk tier once, to the ids that allow it and are not there yet, and reports the rest', async () => {
    const onTiers = vi.fn();
    renderStep({ preview: mixed(rows), onTiers });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    expect(within(screen.getByRole('group', { name: 'Bulk actions' })).getByText('Sharing at the show tier names the show to the server.')).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onTiers).toHaveBeenCalledExactlyOnceWith([1], 'show');
    expect(screen.getByRole('status').textContent).toBe('Changed 1 pattern. 1 cannot use that tier.');
  });

  function rerenderWith(view: ReturnType<typeof renderStep>, client: QueryClient, next: BundlePreview, onTiers = vi.fn()) {
    view.rerender(
      <QueryClientProvider client={client}>
        <AdSieveReviewStep preview={next} patterns={patterns} overrides={{}} refreshing={false}
          onOverride={vi.fn()} onTier={vi.fn()} onTiers={onTiers} onRecheck={vi.fn()} onBack={vi.fn()} onClose={vi.fn()} />
      </QueryClientProvider>,
    );
  }
  const withTier = (id: number, tier: Tier, source = rows) =>
    mixed(source.map((r): [number, Tier, Tier[]] => (r[0] === id ? [id, tier, r[2]] : r)));

  it('keeps a selected pattern selected after a bulk tier change re-checks its body', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onTiers = vi.fn();
    const view = renderStep({ client, preview: mixed(rows), onTiers });
    await userEvent.click(checked()[0]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onTiers).toHaveBeenCalledExactlyOnceWith([1], 'show');
    expect(screen.getByRole('status').textContent).toBe('Changed 1 pattern. 1 cannot use that tier.');
    rerenderWith(view, client, withTier(1, 'show'), onTiers);
    expect(checked()[0].checked).toBe(true);
    expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
    expect((screen.getByRole('button', { name: 'Send 1 pattern' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByRole('group', { name: 'Bulk actions' })).toBeDefined();
  });

  it('moves focus to the tier select, not the page top, after Apply', async () => {
    renderStep({ preview: mixed(rows), onTiers: vi.fn() });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(document.activeElement).toBe(screen.getByRole('combobox', { name: 'Share all at' }));
  });

  it('applies a second bulk tier to the same selection', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const two: Array<[number, Tier, Tier[]]> = [[1, 'all', ['show', 'all', 'network']], [2, 'all', ['show', 'all', 'network']]];
    const onTiers = vi.fn();
    const view = renderStep({ client, preview: mixed(two), onTiers });
    await userEvent.click(screen.getByRole('button', { name: 'Select all' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onTiers).toHaveBeenLastCalledWith([1, 2], 'show');
    const afterFirst = mixed(two.map((r): [number, Tier, Tier[]] => [r[0], 'show', r[2]]));
    rerenderWith(view, client, afterFirst, onTiers);
    expect(screen.getByLabelText('2 of 2 selected')).toBeDefined();
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'network');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onTiers).toHaveBeenLastCalledWith([1, 2], 'network');
    rerenderWith(view, client, mixed(two.map((r): [number, Tier, Tier[]] => [r[0], 'network', r[2]])), onTiers);
    expect(screen.getByLabelText('2 of 2 selected')).toBeDefined();
  });

  it('keeps a selected row that the tier filter now hides, still counted', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderStep({ client, preview: mixed(rows), onTiers: vi.fn() });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'all');
    await userEvent.click(checked()[0]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all All at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    rerenderWith(view, client, withTier(1, 'show'));
    expect(cards()).toEqual(['Pattern 2']);
    expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Send 1 pattern' })).toBeDefined();
  });

  it('Clear selection still clears after an Apply, and a cleared row is not re-selected', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderStep({ client, preview: mixed(rows), onTiers: vi.fn() });
    await userEvent.click(checked()[0]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await userEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    rerenderWith(view, client, withTier(1, 'show'));
    expect(screen.getByLabelText('0 of 4 selected')).toBeDefined();
    expect(checked().some((box) => box.checked)).toBe(false);
  });

  it('leaves the selection as it was when the re-check returns the body unchanged', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderStep({ client, preview: mixed(rows), onTiers: vi.fn() });
    await userEvent.click(checked()[0]);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Share all at' }), 'show');
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    rerenderWith(view, client, mixed(rows.map((r): [number, Tier, Tier[]] => (r[0] === 1 ? [1, 'all', r[2]] : r))));
    expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
  });

  it('falls back to all when the filtered tier empties', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderStep({ client, preview: mixed(rows) });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Filter by tier' }), 'show');
    view.rerender(
      <QueryClientProvider client={client}>
        <AdSieveReviewStep preview={mixed(rows.map((r): [number, Tier, Tier[]] => [r[0], 'all', r[2]]))} patterns={patterns}
          overrides={{}} refreshing={false} onOverride={vi.fn()} onTier={vi.fn()} onTiers={vi.fn()} onRecheck={vi.fn()}
          onBack={vi.fn()} onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    expect(cards()).toHaveLength(4);
  });

  describe('warning filter', () => {
    const NEW = { code: 'new_sponsor', message: 'new sponsor, check the spelling' };
    const LONG = { code: 'long_duration', message: 'long, check for more than one ad' };
    const withWarnings = (base: BundlePreview, w: Record<number, Array<{ code: string; message: string }>>) => ({
      ...base,
      warnings: Object.entries(w).map(([id, warnings]) => ({ id: Number(id), sponsor: 'Acme', warnings })),
    });
    // 1 all new, 2 all new+long, 3 show long, 4 show none
    const flagged = () => withWarnings(mixed(rows), { 1: [NEW], 2: [NEW, LONG], 3: [LONG] });
    const warnSelect = () => screen.getByRole('combobox', { name: 'Filter by warning' });
    const tierSelect = () => screen.getByRole('combobox', { name: 'Filter by tier' });
    const labels = (el: HTMLElement) => within(el).getAllByRole('option').map((o) => o.textContent);

    it('labels a spelling warning generically, not with one pattern\'s sponsor', () => {
      const SPELLING = { code: 'sponsor_spelling', message: 'AdSieve lists this sponsor as Acme Co', suggestion: 'Acme Co' };
      renderStep({ preview: withWarnings(mixed(rows), { 1: [SPELLING] }) });
      expect(labels(warnSelect())).toContain('Sponsor spelled differently on AdSieve (1)');
    });

    it('lists the codes that occur with their messages and counts', () => {
      renderStep({ preview: flagged() });
      expect(labels(warnSelect())).toEqual([
        'All warnings (4)', 'New sponsor, check the spelling (2)', 'Long, check for more than one ad (2)', 'No warnings (1)',
      ]);
    });

    it('filters by a code and by no warnings', async () => {
      renderStep({ preview: flagged() });
      await userEvent.selectOptions(warnSelect(), 'long_duration');
      expect(cards()).toEqual(['Pattern 2', 'Pattern 3']);
      await userEvent.selectOptions(warnSelect(), '@none');
      expect(cards()).toEqual(['Pattern 4']);
    });

    it('combines with the tier filter and keeps each filter counts in step with the other', async () => {
      renderStep({ preview: flagged() });
      await userEvent.selectOptions(warnSelect(), 'long_duration');
      expect(labels(tierSelect())).toEqual(['All tiers (2)', 'All (1)', 'Show (1)']);
      await userEvent.selectOptions(tierSelect(), 'show');
      expect(cards()).toEqual(['Pattern 3']);
      expect(labels(warnSelect())).toEqual([
        'All warnings (2)', 'Long, check for more than one ad (1)', 'No warnings (1)',
      ]);
      expect(screen.getByRole('button', { name: 'Select all Show with warning "long, check for more than one ad"' })).toBeDefined();
    });

    it('falls back to all when the selected code disappears', async () => {
      const client = newClient();
      const view = renderStep({ client, preview: flagged() });
      await userEvent.selectOptions(warnSelect(), 'long_duration');
      rerenderWith(view, client, withWarnings(mixed(rows), { 1: [NEW] }));
      expect(cards()).toHaveLength(4);
      expect((warnSelect() as HTMLSelectElement).value).toBe('');
    });

    it('says nothing matches when the combined filters leave no rows', async () => {
      const client = newClient();
      const view = renderStep({ client, preview: flagged() });
      await userEvent.selectOptions(tierSelect(), 'show');
      await userEvent.selectOptions(warnSelect(), 'long_duration');
      // Pattern 3 loses its warning: both filters stay valid but match nothing.
      rerenderWith(view, client, withWarnings(mixed(rows), { 1: [NEW], 2: [NEW, LONG] }));
      expect(cards()).toEqual([]);
      expect(screen.getByText('No pattern matches these filters.')).toBeDefined();
    });

    it('keeps a selection hidden by a filter, counted and sent', async () => {
      renderStep({ preview: flagged() });
      await userEvent.click(checked()[0]);
      await userEvent.selectOptions(warnSelect(), '@none');
      expect(cards()).toEqual(['Pattern 4']);
      expect(screen.getByLabelText('1 of 4 selected')).toBeDefined();
      expect(screen.getByRole('button', { name: 'Send 1 pattern' })).toBeDefined();
    });

    it('is hidden when no pattern has a warning', () => {
      renderStep({ preview: mixed(rows) });
      expect(screen.queryByRole('combobox', { name: 'Filter by warning' })).toBeNull();
    });

    it('batches and selects the filtered list only', async () => {
      const many = Array.from({ length: 52 }, (_, i): [number, Tier, Tier[]] => [i + 1, 'all', ['all']]);
      const base = mixed(many);
      const p = withWarnings(base, Object.fromEntries(many.slice(0, 51).map(([id]) => [id, [NEW]])));
      renderStep({ preview: p });
      await userEvent.selectOptions(warnSelect(), '@none');
      expect(cards()).toEqual(['Pattern 52']);
      await userEvent.click(screen.getByRole('button', { name: 'Select all without warnings' }));
      expect(screen.getByLabelText('1 of 50 selected')).toBeDefined();
      await userEvent.selectOptions(warnSelect(), 'new_sponsor');
      await userEvent.click(screen.getByRole('button', { name: 'Select first 49' }));
      expect(screen.getByLabelText('50 of 50 selected')).toBeDefined();
      await userEvent.click(screen.getByRole('button', { name: 'Clear with warning "new sponsor, check the spelling" selection' }));
      expect(screen.getByLabelText('1 of 50 selected')).toBeDefined();
    });
  });
});

describe('review refresh ordering', () => {
  it('ignores an older response while a newer edit waits for its check', async () => {
    let finishFirst!: (value: BundlePreview) => void;
    let finishSecond!: (value: BundlePreview) => void;
    mockPreview.mockReturnValueOnce(new Promise<BundlePreview>((resolve) => { finishFirst = resolve; }));
    mockPreview.mockReturnValueOnce(new Promise<BundlePreview>((resolve) => { finishSecond = resolve; }));
    const onPreview = vi.fn();
    const { result } = renderHook(() => useReviewRefresh({
      ids: [3], overrides: {}, onOverrides: vi.fn(), onPreview, onError: vi.fn(),
    }));
    act(() => { void result.current.recheck(); });
    act(() => result.current.chooseTier(3, 'show'));
    await act(async () => finishFirst(preview()));
    expect(onPreview).not.toHaveBeenCalled();
    expect(result.current.refreshing).toBe(true);
    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2));
    const updated = preview({ submissions: [submissionEntry(3, 'show', body({ tier: 'show' }))] });
    await act(async () => finishSecond(updated));
    expect(onPreview).toHaveBeenCalledExactlyOnceWith(updated);
    expect(result.current.refreshing).toBe(false);
  });

  it('reports applied, and superseded for a replaced check even when it fails', async () => {
    let failFirst!: (reason: Error) => void;
    mockPreview.mockReturnValueOnce(new Promise<BundlePreview>((_, reject) => { failFirst = reject; }));
    mockPreview.mockResolvedValueOnce(preview());
    const { result } = renderHook(() => useReviewRefresh({
      ids: [3], overrides: {}, onOverrides: vi.fn(), onPreview: vi.fn(), onError: vi.fn(),
    }));
    let first!: Promise<string>;
    act(() => { first = result.current.recheck(); });
    let second = '';
    await act(async () => { second = await result.current.recheck(); });
    await act(async () => failFirst(new Error('late')));
    expect(await first).toBe('superseded');
    expect(second).toBe('applied');
  });

  it('ignores an in-flight check after leaving the review', async () => {
    let finish!: (value: BundlePreview) => void;
    mockPreview.mockReturnValueOnce(new Promise<BundlePreview>((resolve) => { finish = resolve; }));
    const onPreview = vi.fn();
    const { result } = renderHook(() => useReviewRefresh({
      ids: [3], overrides: {}, onOverrides: vi.fn(), onPreview, onError: vi.fn(),
    }));
    act(() => { void result.current.recheck(); });
    act(() => result.current.reset());
    await act(async () => finish(preview()));
    expect(onPreview).not.toHaveBeenCalled();
    expect(result.current.refreshing).toBe(false);
  });

  it('omits the static Share at label when only one tier is allowed', () => {
    renderStep({
      preview: preview({
        tiers: [{ id: 3, allowed: ['all'], narrowest: 'all' }],
        submissions: [submissionEntry(3, 'all', body())],
      }),
    });
    expect(screen.queryByText('Share at')).toBeNull();
    expect(screen.getByRole('button', { name: 'Edit sponsor' })).toBeDefined();
  });
});
