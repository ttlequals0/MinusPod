import { render as rtlRender, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PatternExportDialog } from './PatternExportDialog';
import type { AdPattern } from '../api/patterns';
import { MARKUP, MARKUP_LONG, expectLiteralMarkup } from '../test/untrustedMarkup';

const mockPreview = vi.fn();

const mockConsent = { value: 'receive' };
const forced: { recheck: 'superseded' | null } = { recheck: null };
const mockStartSync = vi.fn();

vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  getCommunitySyncStatus: () => Promise.resolve({ consent: mockConsent.value, running: false }),
  startCommunitySync: (...a: unknown[]) => mockStartSync(...a),
  submitCommunityPatterns: () => Promise.resolve({ items: [] }),
  getCommunityOutbox: () => Promise.resolve({ items: [] }),
}));

vi.mock('../hooks/useReviewRefresh', async (importOriginal) => {
  const real = await importOriginal<typeof import('../hooks/useReviewRefresh')>();
  return {
    ...real,
    useReviewRefresh: (options: Parameters<typeof real.useReviewRefresh>[0]) => {
      const refresh = real.useReviewRefresh(options);
      const recheck: typeof refresh.recheck = async (...args) => {
        const result = await refresh.recheck(...args);
        return forced.recheck ?? result;
      };
      return { ...refresh, recheck };
    },
  };
});
vi.mock('../hooks/useLlmEnabled', async () => (await import('../test/llmEnabled')).llmEnabledMock);
vi.mock('../api/patternCleanup', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patternCleanup')>()),
  runPatternCleanup: () => Promise.resolve({ runId: 5 }),
  getPatternCleanupStatus: () => Promise.resolve({ inProgress: false, lastSummary: { status: 'completed', error: null } }),
  getPatternCleanupSuggestions: () => Promise.resolve([]),
}));

function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  previewExportBundle: (...a: unknown[]) => mockPreview(...a),
}));

const pattern: AdPattern = {
  id: 3, scope: 'global', network_id: null, podcast_id: null, dai_platform: null,
  text_template: MARKUP_LONG, intro_variants: '[]', outro_variants: '[]', sponsor: `Acme ${MARKUP}`,
  confirmation_count: 1, false_positive_count: 0, last_matched_at: null,
  created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null,
};

describe('PatternExportDialog untrusted markup', () => {
  it('offers local and imported patterns for readiness and keeps every source downloadable', async () => {
    render(<PatternExportDialog open patterns={[
      { ...pattern, source: 'local', sponsor: 'Local sponsor' },
      { ...pattern, id: 4, source: 'imported', sponsor: 'Imported sponsor' },
      { ...pattern, id: 5, source: 'community', sponsor: 'Synced sponsor' },
    ]} onClose={() => {}} />);
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    expect(screen.getByText('Local sponsor')).toBeDefined();
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    expect(screen.queryByText('Synced sponsor')).toBeNull();
    expect(screen.getByText('Unchanged AdSieve patterns are left out; edit one to submit it as a variant.')).toBeDefined();
    await userEvent.click(screen.getByRole('radio', { name: /Download as JSON/ }));
    expect(screen.getByText('Local sponsor')).toBeDefined();
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    expect(screen.getByText('Synced sponsor')).toBeDefined();
  });

  it('leaves SponsorBlock patterns out of the AdSieve check and says how many', async () => {
    render(<PatternExportDialog open patterns={[
      { ...pattern, id: 4, source: 'local', sponsor: 'Local sponsor' },
      { ...pattern, id: 5, source: 'sponsorblock', sponsor: 'Learned sponsor' },
      { ...pattern, id: 6, source: 'sponsorblock', sponsor: 'Other learned' },
    ]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    expect(screen.getByText('Local sponsor')).toBeDefined();
    expect(screen.queryByText('Learned sponsor')).toBeNull();
    expect(screen.getByTestId('sponsorblock-skipped').textContent).toBe('2 patterns learned from SponsorBlock data left out, which cannot be shared to AdSieve.');
    await userEvent.click(screen.getByRole('radio', { name: /Download as JSON/ }));
    expect(screen.getByText('Learned sponsor')).toBeDefined();
    expect(screen.queryByTestId('sponsorblock-skipped')).toBeNull();
  });

  it('lists an edited AdSieve pattern for readiness without a sponsor edit button', async () => {
    render(<PatternExportDialog open patterns={[
      { ...pattern, id: 4, source: 'community', sponsor: 'Edited sponsor', adsieveEditState: 'edited' },
      { ...pattern, id: 5, source: 'community', sponsor: 'Synced sponsor', adsieveEditState: 'unedited' },
      { ...pattern, id: 6, source: 'community', sponsor: 'Unsynced sponsor', adsieveEditState: 'not_synced' },
    ]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    expect(screen.getByText('Edited sponsor')).toBeDefined();
    expect(screen.queryByText('Synced sponsor')).toBeNull();
    expect(screen.queryByText('Unsynced sponsor')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
  });

  it('lists the pattern text and sponsor as literal text', () => {
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    expectLiteralMarkup();
  });

  it('shows readiness reasons and sponsors as literal text', async () => {
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 1, rejected_count: 1, pattern_count: 1,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      warnings: [{ id: 3, sponsor: `Acme ${MARKUP}`, warnings: [{ code: 'other', message: `Warn ${MARKUP}` }] }],
      rejected: [{ id: 4, sponsor: `Beta ${MARKUP}`, reasons: [`Reason ${MARKUP}`] }],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText(/Rejected patterns/);
    expectLiteralMarkup(document.querySelector('[role="dialog"]') ?? document.body);
  });

  it('shows the spelling AdSieve lists as text in the summary, with no edit control there', async () => {
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 1, rejected_count: 0, pattern_count: 1,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      warnings: [{ id: 3, sponsor: 'Acme', warnings: [{ code: 'sponsor_spelling', message: 'AdSieve lists this sponsor as Acme Co', suggestion: 'Acme Co' }] }],
      rejected: [],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    expect(await screen.findByText('AdSieve lists this sponsor as Acme Co')).toBeDefined();
    expect(screen.queryByRole('button', { name: /^Use / })).toBeNull();
  });

  it('names a nameless show-tier pattern by its category and keeps the fallback for one that needs a name', async () => {
    const nameless = { ...pattern, sponsor: null };
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 1, rejected_count: 2, pattern_count: 5,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      warnings: [{ id: 4, sponsor: null, warnings: [{ code: 'other', message: 'check it' }] }],
      rejected: [
        { id: 5, sponsor: null, reasons: ['too short'] },
        { id: 6, sponsor: null, reasons: ['name is required'] },
      ],
    });
    render(<PatternExportDialog open patterns={[
      { ...nameless, id: 3, category: 'outro' },
      { ...nameless, id: 4, category: 'outro' },
      { ...nameless, id: 5, category: 'outro' },
      { ...nameless, id: 6, category: 'cross_promo' },
      { ...nameless, id: 7, category: 'sponsor' },
    ]} onClose={() => {}} />);
    expect(screen.getAllByText('Outro')).toHaveLength(3);
    expect(screen.getAllByText('(unknown sponsor)')).toHaveLength(2);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    const group = async (label: RegExp) => within((await screen.findByText(label)).closest('details') as HTMLElement);
    const ready = await group(/^Ready \(1\)$/);
    expect(ready.getByText('Outro')).toBeDefined();
    const warned = await group(/^Ready with warnings/);
    expect(warned.getByText('Outro')).toBeDefined();
    const rejected = await group(/^Rejected patterns/);
    expect(rejected.getByText('Outro')).toBeDefined();
    expect(rejected.getByText('(unknown sponsor)')).toBeDefined();
  });

  it('reads the counts as one list and says why patterns were left out', async () => {
    mockPreview.mockResolvedValue({
      ready: [3, 5, 6], ready_count: 3, warning_count: 1, rejected_count: 1, pattern_count: 3,
      omitted_count: 2, omitted_reasons: { disabled: 1, unused: 1 },
      warnings: [{ id: 3, sponsor: 'Acme', warnings: [{ code: 'other', message: 'check the sponsor' }] }],
      rejected: [{ id: 4, sponsor: 'Beta', reasons: ['too short'] }],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText(/Rejected patterns/);
    const line = screen.getByText(/left out/).textContent;
    expect(line).toBe('3 ready (1 with warnings), 1 rejected, 2 left out: 1 disabled, 1 not matched recently.');
  });

  it('counts patterns that wait for their automatic review among those left out', async () => {
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 3,
      omitted_count: 2, omitted_reasons: { disabled: 0, unused: 0, submitted: 0, queued: 2 },
      warnings: [], rejected: [],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    expect((await screen.findByText(/left out/)).textContent).toBe('1 ready, 0 rejected, 2 left out: 2 waiting for automatic review.');
  });

  it('shows the narrowest sharing tier and the wider ones on each ready row', async () => {
    mockPreview.mockResolvedValue({
      ready: [3, 5], ready_count: 2, warning_count: 0, rejected_count: 1, pattern_count: 3,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      tiers: [
        { id: 3, allowed: ['show', 'ad_platform', 'network', 'all'], narrowest: 'show' },
        { id: 5, allowed: ['network'], narrowest: 'network' },
      ],
      warnings: [],
      rejected: [{ id: 4, sponsor: 'Beta', reasons: ["this show's feed is private, so the pattern cannot be shared at show level"] }],
    });
    render(<PatternExportDialog open patterns={[pattern, { ...pattern, id: 5, sponsor: 'Widgetco' }]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText('Ready (2)');
    const rows = screen.getAllByRole('listitem');
    expect(rows[0].textContent).toContain('#3');
    expect(rows[0].textContent).toContain('Show');
    expect(rows[0].textContent).toContain('also Ad platform, Network, All');
    expect(rows[1].textContent).toContain('Widgetco');
    expect(rows[1].textContent).toContain('Network');
    expect(rows[1].textContent).not.toContain('also');
    expect(screen.getByText(/feed is private/)).toBeDefined();
  });

  it('offers Submit to AdSieve only with Receive and contribute, then reviews after the catalog update', async () => {
    const ready = {
      ready: [3], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
      tiers: [{ id: 3, allowed: ['all'], narrowest: 'all' }],
      submissions: [{ id: 3, tier: 'all', body: { text_template: 'Acme text', sponsor: 'Acme', source_language: 'en', tier: 'all' } }],
      dedupe: [{ id: 3, band: 'new', communityId: null, similarity: null }],
    };
    mockPreview.mockResolvedValue(ready);
    mockStartSync.mockResolvedValue({ started: true });
    mockConsent.value = 'receive';
    const { unmount } = render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText('Ready (1)');
    expect(screen.queryByRole('button', { name: 'Submit to AdSieve' })).toBeNull();
    expect(screen.getByText(/choose Receive and contribute in Settings/)).toBeDefined();
    unmount();
    mockConsent.value = 'contribute';
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    const submit = await screen.findByRole('button', { name: 'Submit to AdSieve' });
    await vi.waitFor(() => expect((submit as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(submit);
    expect(await screen.findByText('Updating the AdSieve catalog')).toBeDefined();
    expect(await screen.findByRole('region', { name: 'Pattern 3' }, { timeout: 4000 })).toBeDefined();
    expect(mockStartSync).toHaveBeenCalled();
    // Two checks before the review (one per render above) plus the one after the catalog update.
    expect(mockPreview).toHaveBeenCalledTimes(3);
  });

  const readyPreview = {
    ready: [3], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1,
    omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
    tiers: [{ id: 3, allowed: ['all'], narrowest: 'all' }],
    submissions: [{ id: 3, tier: 'all', body: { text_template: 'Acme text', sponsor: 'Acme', source_language: 'en', tier: 'all' } }],
    dedupe: [{ id: 3, band: 'new', communityId: null, similarity: null }],
  };

  async function startCatalogUpdate(onClose: () => void, beforeSubmit?: () => void) {
    mockPreview.mockResolvedValue(readyPreview);
    mockStartSync.mockResolvedValue({ started: true });
    mockConsent.value = 'contribute';
    render(<PatternExportDialog open patterns={[pattern]} onClose={onClose} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    const submit = await screen.findByRole('button', { name: 'Submit to AdSieve' });
    await vi.waitFor(() => expect((submit as HTMLButtonElement).disabled).toBe(false));
    beforeSubmit?.();
    await userEvent.click(submit);
    await screen.findByText('Updating the AdSieve catalog');
  }

  afterEach(() => { forced.recheck = null; });

  const mixedPreview = {
    ...readyPreview,
    ready: [3, 4, 5], ready_count: 3, warning_count: 1, rejected_count: 1, pattern_count: 4,
    warnings: [{ id: 5, sponsor: 'Warny', warnings: [{ code: 'w1', message: 'Short text' }] }],
    rejected: [{ id: 6, sponsor: 'Bad', reasons: ['Too short'] }],
    tiers: [3, 4, 5].map((id) => ({ id, allowed: ['all'], narrowest: 'all' })),
  };

  async function openMixedReadiness() {
    mockPreview.mockResolvedValue(mixedPreview);
    mockStartSync.mockResolvedValue({ started: true });
    mockConsent.value = 'contribute';
    render(<PatternExportDialog open patterns={[pattern, { ...pattern, id: 4 }, { ...pattern, id: 5 }, { ...pattern, id: 6 }]} onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText('Ready (2)');
  }

  it('checks both ready groups by default, outside the summaries, with none for Rejected', async () => {
    await openMixedReadiness();
    const clean = screen.getByRole('checkbox', { name: 'Include Ready (2)' }) as HTMLInputElement;
    const warned = screen.getByRole('checkbox', { name: 'Include Ready with warnings (1)' }) as HTMLInputElement;
    expect(clean.checked).toBe(true);
    expect(warned.checked).toBe(true);
    expect(clean.closest('summary')).toBeNull();
    expect(warned.closest('summary')).toBeNull();
    expect(screen.getAllByRole('checkbox')).toHaveLength(2);
    expect(screen.queryByText(/go to review/)).toBeNull();
  });

  it('sends only the clean ids to the review when Ready with warnings is unticked', async () => {
    await openMixedReadiness();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Include Ready with warnings (1)' }));
    expect(screen.getByText('2 of 3 ready patterns go to review.')).toBeDefined();
    mockPreview.mockClear();
    await userEvent.click(screen.getByRole('button', { name: 'Submit to AdSieve' }));
    await vi.waitFor(() => expect(mockPreview).toHaveBeenCalled(), { timeout: 4000 });
    expect(mockPreview.mock.calls[0][0]).toEqual([3, 4]);
  });

  it('disables Submit and says why when no group is checked', async () => {
    await openMixedReadiness();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Include Ready (2)' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Include Ready with warnings (1)' }));
    expect((screen.getByRole('button', { name: 'Submit to AdSieve' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('Choose at least one group to submit.')).toBeDefined();
  });

  it('closes during the catalog update, and the late finish changes nothing', async () => {
    const onClose = vi.fn();
    await startCatalogUpdate(onClose);
    const checks = mockPreview.mock.calls.length;
    await userEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    await new Promise((resolve) => setTimeout(resolve, 1600));
    expect(mockPreview.mock.calls.length).toBe(checks);
    expect(screen.queryByRole('region', { name: 'Pattern 3' })).toBeNull();
    expect(screen.getByText('Updating the AdSieve catalog')).toBeDefined();
  });

  it('shows a failed re-check in the review and keeps Check again available', async () => {
    await startCatalogUpdate(vi.fn());
    await screen.findByRole('region', { name: 'Pattern 3' }, { timeout: 4000 });
    await userEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    const again = await screen.findByRole('button', { name: 'Check again with the new text' });
    mockPreview.mockRejectedValueOnce(new Error('Check failed'));
    await userEvent.click(again);
    expect((await screen.findByRole('alert')).textContent).toBe('Check failed');
    expect(screen.getByRole('button', { name: 'Check again with the new text' })).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Check again with the new text' }));
    await vi.waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(screen.getByRole('button', { name: 'Review with cleanup first' })).toBeDefined();
  });

  it('does not open the review when the check after the catalog update is superseded', async () => {
    await startCatalogUpdate(vi.fn(), () => { forced.recheck = 'superseded'; });
    const checks = mockPreview.mock.calls.length;
    await vi.waitFor(() => expect(mockPreview.mock.calls.length).toBeGreaterThan(checks), { timeout: 4000 });
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.queryByRole('region', { name: 'Pattern 3' })).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('keeps Check again when the re-check after cleanup is superseded', async () => {
    await startCatalogUpdate(vi.fn());
    await screen.findByRole('region', { name: 'Pattern 3' }, { timeout: 4000 });
    await userEvent.click(screen.getByRole('button', { name: 'Review with cleanup first' }));
    const again = await screen.findByRole('button', { name: 'Check again with the new text' });
    forced.recheck = 'superseded';
    await userEvent.click(again);
    await vi.waitFor(() => expect((screen.getByRole('button', { name: 'Check again with the new text' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByRole('button', { name: 'Review with cleanup first' })).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('closes during the catalog update with Escape', async () => {
    const onClose = vi.fn();
    await startCatalogUpdate(onClose);
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('updates the modal header by phase, uses a 2-button readiness footer, and formats selection badges and templates', async () => {
    const shortTemplate = 'Short ad text.';
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0, submitted: 0 },
      warnings: [], rejected: [],
      tiers: [{ id: 3, allowed: ['all'], narrowest: 'all' }],
      submissions: [{ id: 3, tier: 'all', body: { text_template: shortTemplate, sponsor: 'Acme', source_language: 'en', tier: 'all' } }],
      dedupe: [{ id: 3, band: 'new', communityId: null, similarity: null }],
    });
    mockStartSync.mockResolvedValue({ started: true });
    mockConsent.value = 'contribute';
    render(<PatternExportDialog open patterns={[
      { ...pattern, id: 3, sponsor: 'Acme', scope: 'global', text_template: shortTemplate },
      { ...pattern, id: 4, source: 'community', sponsor: 'Edited sponsor', adsieveEditState: 'edited', text_template: 'y'.repeat(110) },
    ]} onClose={() => {}} />);

    expect(screen.getByRole('dialog', { name: 'Export patterns' })).toBeDefined();
    expect(screen.getByText('Pick the patterns to download or check for AdSieve sharing.')).toBeDefined();
    expect(screen.getByText(shortTemplate)).toBeDefined();
    expect(screen.queryByText(`${shortTemplate}...`)).toBeNull();
    expect(screen.getByText(`${'y'.repeat(100)}...`)).toBeDefined();

    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    expect(screen.getByRole('dialog', { name: 'Share to AdSieve' })).toBeDefined();
    expect(screen.getByText('Pick the patterns to check for AdSieve sharing.')).toBeDefined();
    expect(screen.getAllByText('Global')).toHaveLength(2);
    expect(screen.getByText('AdSieve')).toBeDefined();

    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    await userEvent.type(screen.getByLabelText('Sponsor'), ' Inc');
    expect(screen.getByText('Edited')).toBeDefined();

    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    expect(await screen.findByText('Review which patterns are ready before submitting.')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Back' })).toBeDefined();
    expect(screen.getByRole('button', { name: 'Submit to AdSieve' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Close' })).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'Submit to AdSieve' }));
    expect(await screen.findByText('Updating the AdSieve catalog...')).toBeDefined();
    await screen.findByRole('region', { name: 'Pattern 3' }, { timeout: 4000 });
    expect(screen.queryByText('Review which patterns are ready before submitting.')).toBeNull();
    expect(screen.queryByText('Updating the AdSieve catalog...')).toBeNull();
  });
});
