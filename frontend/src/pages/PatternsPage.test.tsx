import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PatternsPage from './PatternsPage';
import { MARKUP, MARKUP_LONG, expectLiteralMarkup } from '../test/untrustedMarkup';

const mockGetPatterns = vi.fn().mockResolvedValue([]);
const mockGetPattern = vi.fn();
const mockPreview = vi.fn();
const mockVote = vi.fn();
const mockProtectPattern = vi.fn();
const mockGetDetections = vi.fn().mockResolvedValue({
  detections: [], total: 0, page: 1, totalPages: 1, limit: 20,
  counts: {
    total: 0, needsReview: 0, pending: 0, rejected: 0,
    accepted: 0, confirmed: 0, dismissed: 0,
  },
  cutSummary: {
    count: 0, durationSeconds: 0, byCategory: {},
    distinctSponsors: 0, distinctPodcasts: 0,
  },
});

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  getPatterns: (...a: unknown[]) => mockGetPatterns(...a),
  getPattern: (...a: unknown[]) => mockGetPattern(...a),
  voteOnPattern: (...a: unknown[]) => mockVote(...a),
  previewExportBundle: (...a: unknown[]) => mockPreview(...a),
  protectPattern: (...a: unknown[]) => mockProtectPattern(...a),
  getPatternStats: vi.fn().mockResolvedValue({
    total: 0, active: 0, inactive: 0,
    by_scope: { global: 0, network: 0, platform: 4, podcast: 0 },
    no_sponsor: 0, never_matched: 0, stale_count: 0,
    high_false_positive_count: 0,
    stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [],
  }),
  getMergeSuggestions: vi.fn().mockResolvedValue([]),
}));
vi.mock('../api/detections', () => ({
  getDetections: (...a: unknown[]) => mockGetDetections(...a),
}));

vi.mock('../api/sponsors', () => ({
  getSponsors: vi.fn().mockResolvedValue([]),
  deleteSponsor: vi.fn(), addSponsor: vi.fn(), updateSponsor: vi.fn(),
}));
vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  getCommunitySyncStatus: (...a: unknown[]) => mockSyncStatus(...a),
}));

const mockSyncStatus = vi.fn().mockResolvedValue({
  enabled: false, cron: '', lastRun: null, lastError: null,
  manifestVersion: null, lastSummary: null,
});

const mockCleanupStatus = vi.fn().mockResolvedValue({ pending: { total: 0, byKind: {} } });
const mockCleanupSuggestions = vi.fn().mockResolvedValue([]);
vi.mock('../api/patternCleanup', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patternCleanup')>()),
  getPatternCleanupStatus: (...a: unknown[]) => mockCleanupStatus(...a),
  getPatternCleanupSuggestions: (...a: unknown[]) => mockCleanupSuggestions(...a),
  getSponsorCleanupSuggestions: vi.fn().mockResolvedValue([]),
}));

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="loc" data-path={`${location.pathname}${location.hash}`}>{location.search}</div>;
}

function renderPage(initialEntry = '/patterns') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <PatternsPage />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const basePattern = {
  scope: 'global', network_id: null, podcast_id: null, dai_platform: null,
  text_template: 'x'.repeat(60), intro_variants: '[]', outro_variants: '[]',
  confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
  created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, disabled_at: null, disabled_reason: null,
};

describe('PatternsPage ?id= deep link', () => {
  it('opens the detail for an id in the loaded list and clears the param', async () => {
    mockGetPatterns.mockResolvedValueOnce([{ ...basePattern, id: 5, sponsor: 'ListedCo' }]);
    renderPage('/patterns?id=5');
    expect(await screen.findByRole('dialog')).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(''));
    expect(mockGetPattern).not.toHaveBeenCalled();
  });

  it('fetches the pattern by id when it is not in the loaded list', async () => {
    mockGetPatterns.mockResolvedValueOnce([{ ...basePattern, id: 1, sponsor: 'Other' }]);
    mockGetPattern.mockResolvedValueOnce({ ...basePattern, id: 99, sponsor: 'InactiveCo', is_active: false });
    renderPage('/patterns?id=99');
    expect(await screen.findByRole('dialog')).toBeTruthy();
    expect(mockGetPattern).toHaveBeenCalledWith(99);
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(''));
  });

  it('drops the param without a dialog when the id does not exist', async () => {
    mockGetPattern.mockRejectedValueOnce(new Error('404'));
    renderPage('/patterns?id=12345');
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe(''));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('PatternsPage detail dialog after a vote', () => {
  afterEach(() => {
    mockGetPatterns.mockReset().mockResolvedValue([]);
    mockGetPattern.mockReset();
    mockVote.mockReset();
    mockSyncStatus.mockReset().mockResolvedValue({
      enabled: false, cron: '', lastRun: null, lastError: null, manifestVersion: null, lastSummary: null,
    });
  });

  it('keeps showing the downvote, the off status and the undo state once the list drops the row', async () => {
    const listed = {
      ...basePattern, id: 7, sponsor: 'Acme', source: 'community', community_id: 'a1b2c3d4-0000-4000-8000-000000000001',
      community_vote: null,
    };
    const voted = { ...listed, community_vote: 'down', is_active: false, disabled_reason: 'downvoted' };
    let downvoted = false;
    mockGetPatterns.mockImplementation(async () => (downvoted ? [] : [listed]));
    mockGetPattern.mockImplementation(async () => voted);
    mockVote.mockImplementation(async () => { downvoted = true; return voted; });
    mockSyncStatus.mockResolvedValue({ consent: 'contribute', communityPatternsMatchingEnabled: true });
    const user = userEvent.setup();
    renderPage();
    await user.click((await screen.findAllByRole('button', { name: /View pattern 7:/ }))[0]);
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect((within(dialog).getByRole('button', { name: 'Downvote' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(within(dialog).getByRole('button', { name: 'Downvote' }));
    const confirm = (await screen.findAllByRole('dialog')).slice(-1)[0];
    await user.click(within(confirm).getByRole('button', { name: 'Downvote' }));
    await waitFor(() => expect(mockVote).toHaveBeenCalledWith(7, 'down', 'false_positive'));
    await waitFor(() => expect(within(dialog).getByText('Inactive')).toBeDefined());
    expect(within(dialog).getByText('You downvoted this pattern, so it stays off here.')).toBeDefined();
    expect(within(dialog).getByRole('button', { name: 'Downvote' }).getAttribute('aria-pressed')).toBe('true');
  });
});

describe('PatternsPage tabs', () => {
  it('has Sponsors as the last tab and renders it in the matching panel', async () => {
    renderPage('/patterns?tab=sponsors&q=acme');
    const tabs = await screen.findAllByRole('tab');
    const last = tabs[tabs.length - 1];
    expect(last.textContent).toBe('Sponsors');
    expect(last.getAttribute('aria-selected')).toBe('true');
    const panel = document.getElementById(last.getAttribute('aria-controls')!);
    expect(panel?.getAttribute('role')).toBe('tabpanel');
    const search = await screen.findByPlaceholderText('Search by name, alias, category...');
    expect(panel?.contains(search)).toBe(true);
    expect((search as HTMLInputElement).value).toBe('acme');
  });

  it('does not push the sponsors ?q= into the patterns search', async () => {
    const user = userEvent.setup();
    renderPage('/patterns?tab=sponsors&q=acme');
    await user.click(await screen.findByRole('tab', { name: 'Patterns' }));
    const box = await screen.findByPlaceholderText(/search/i);
    expect((box as HTMLInputElement).value).toBe('');
  });

  it.each([[[], '0 patterns'], [[{ ...basePattern, id: 1 }], '1 pattern'], [[{ ...basePattern, id: 1 }, { ...basePattern, id: 2 }], '2 patterns']])(
    'counts %j as %s', async (rows, text) => {
      mockGetPatterns.mockResolvedValueOnce(rows);
      renderPage();
      expect(await screen.findByText(text, { exact: true })).toBeDefined();
    });

  it('shows the patterns tab by default', async () => {
    renderPage();
    const tab = await screen.findByRole('tab', { name: 'Patterns' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
  });

  it('renders a segment category badge on a pattern row', async () => {
    mockGetPatterns.mockResolvedValueOnce([
      {
        id: 1, scope: 'global', network_id: null, podcast_id: null,
        dai_platform: null, text_template: 'x'.repeat(60),
        intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme',
        confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
        created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
        is_active: true, disabled_at: null, disabled_reason: null,
        category: 'cross_promo',
      },
    ]);
    renderPage();
    expect(await screen.findAllByText('Cross-promo')).not.toHaveLength(0);
  });

  it('truncates a long podcast badge in the card with the full name as title and text', async () => {
    const name = 'The Daily Tech Show: Strange, Dark & Mysterious Stories';
    mockGetPatterns.mockResolvedValueOnce([
      {
        id: 7, scope: 'podcast', network_id: null, podcast_id: 'p', podcast_name: name,
        dai_platform: null, text_template: null, intro_variants: '[]', outro_variants: '[]',
        sponsor: 'A'.repeat(60), confirmation_count: 0, false_positive_count: 0,
        last_matched_at: null, created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
        is_active: true, disabled_at: null, disabled_reason: null,
      },
    ]);
    renderPage();
    const badge = (await screen.findAllByTitle(name))[0];
    expect(badge.textContent).toBe(name);
    expect(badge.firstElementChild?.className).toContain('truncate');
    expect(badge.parentElement?.className).toContain('min-w-0');
    expect(screen.getAllByRole('button', { name: /View pattern 7/ })[0].className).toContain('truncate');
  });

  it('renders one direct child per subgrid row on every card variant', async () => {
    const base = {
      scope: 'global', network_id: null, podcast_id: null, dai_platform: null, text_template: null,
      intro_variants: '[]', outro_variants: '[]', confirmation_count: 0, false_positive_count: 0,
      last_matched_at: null, created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
      is_active: true, disabled_at: null, disabled_reason: null,
    };
    mockGetPatterns.mockResolvedValueOnce([
      { ...base, id: 1, sponsor: 'Acme' },
      { ...base, id: 2, sponsor: 'Globex', created_by: 'user', source: 'community', community_id: 'g-1', version: 1, is_active: false, text_template: 'x'.repeat(90) },
    ]);
    renderPage();
    for (const id of [1, 2]) {
      const card = (await screen.findAllByRole('button', { name: new RegExp(`View pattern ${id}:`) }))[0].parentElement as HTMLElement;
      expect(card.className).toContain('row-span-9');
      expect(card.children).toHaveLength(9);
    }
  });

  it('shows each pattern source as a chip in the card header row', async () => {
    const base = { ...basePattern, sponsor: 'Acme' };
    mockGetPatterns.mockResolvedValueOnce([
      { ...base, id: 11 },
      { ...base, id: 12, source: 'imported' },
      { ...base, id: 13, source: 'community', community_id: 'abc12345', version: 2 },
    ]);
    renderPage();
    for (const [id, text] of [[11, 'Local'], [12, 'Imported'], [13, 'AdSieve']] as const) {
      const card = (await screen.findAllByRole('button', { name: new RegExp(`View pattern ${id}:`) }))[0].parentElement as HTMLElement;
      const chip = within(card.children[0] as HTMLElement).getByText(text);
      expect(chip.closest('button')).toBeNull();
    }
  });

  it('offers a SponsorBlock source filter, shows its chip and no AdSieve controls', async () => {
    mockGetPatterns.mockResolvedValueOnce([{ ...basePattern, id: 21, sponsor: 'Acme', source: 'sponsorblock' }]);
    renderPage();
    const card = (await screen.findAllByRole('button', { name: /View pattern 21:/ }))[0].parentElement as HTMLElement;
    expect(within(card).getByText('SponsorBlock')).toBeTruthy();
    expect(within(card).queryByRole('button', { name: /Protect|Upvote|Downvote/ })).toBeNull();
    const select = screen.getByLabelText('Source') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.textContent)).toContain('SponsorBlock');
    expect(Array.from(select.options).some((o) => o.value === 'sponsorblock')).toBe(true);
  });

  it('shows a Stale badge on a stale community pattern', async () => {
    mockGetPatterns.mockResolvedValueOnce([
      {
        id: 2, scope: 'global', network_id: null, podcast_id: null,
        dai_platform: null, text_template: 'x'.repeat(60),
        intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme',
        confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
        created_at: '2020-01-01T00:00:00Z', created_from_episode_id: null,
        is_active: true, disabled_at: null, disabled_reason: null,
        source: 'community', community_id: 'abc12345', version: 1,
        trust: 'stale',
      },
    ]);
    renderPage();
    expect(await screen.findAllByText('Stale')).not.toHaveLength(0);
  });

  it('does not show a trust badge on an active local pattern', async () => {
    mockGetPatterns.mockResolvedValueOnce([
      {
        id: 3, scope: 'global', network_id: null, podcast_id: null,
        dai_platform: null, text_template: 'x'.repeat(60),
        intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme',
        confirmation_count: 0, false_positive_count: 0,
        last_matched_at: '2026-08-01T00:00:00Z',
        created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
        is_active: true, disabled_at: null, disabled_reason: null,
        source: 'local', trust: 'active',
      },
    ]);
    renderPage();
    await screen.findAllByText('Acme');
    expect(screen.queryByText('Stale')).toBeNull();
    expect(screen.queryByText('Unproven')).toBeNull();
  });

  it('switches to the ad review tab on click', async () => {
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Ad review' }));
    expect(mockGetDetections).toHaveBeenCalled();
  });

  it('opens the ad review tab from the URL', async () => {
    renderPage('/patterns?tab=ad-review');
    const tab = await screen.findByRole('tab', { name: 'Ad review' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
  });

  it('selects Cleanup from its deep link', async () => {
    renderPage('/patterns?tab=cleanup');
    expect(await screen.findByRole('tab', { name: 'Cleanup', selected: true })).toBeDefined();
  });
});

describe('PatternsPage community matching switch', () => {
  const community = (id: number, protectedFromSync: number) => ({
    ...basePattern, id, sponsor: 'Acme', source: 'community', community_id: `abc1234${id}`, version: 1,
    protected_from_sync: protectedFromSync, trust: 'active',
  });

  it('shows the banner with a link to AdSieve settings and a Not used badge on unprotected community rows only', async () => {
    mockSyncStatus.mockResolvedValueOnce({ communityPatternsMatchingEnabled: false, lastRun: null });
    mockGetPatterns.mockResolvedValueOnce([community(1, 0), community(2, 1)]);
    renderPage();
    expect(await screen.findByText(/is off, so AdSieve patterns are not matched/)).toBeDefined();
    expect(screen.getByRole('link', { name: 'Change this in Settings' }).getAttribute('href')).toBe('/settings#adsieve');
    // One badge in the card list and one in the table, for the unprotected row only.
    expect(screen.getAllByText('Not used')).toHaveLength(2);
  });

  it('shows a dismissible alert when toggling protect fails', async () => {
    mockSyncStatus.mockResolvedValueOnce({ communityPatternsMatchingEnabled: true, lastRun: null });
    mockGetPatterns.mockResolvedValueOnce([community(1, 0)]);
    mockProtectPattern.mockRejectedValueOnce(new Error('Could not protect pattern'));
    const user = userEvent.setup();
    renderPage();
    const protectBtn = (await screen.findAllByRole('button', { name: 'Protect from sync' }))[0];
    await user.click(protectBtn);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Could not protect pattern');
    await user.click(within(alert).getByRole('button', { name: 'Dismiss error' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('only adds ellipsis when pattern text_template exceeds truncation limits', async () => {
    mockGetPatterns.mockResolvedValueOnce([
      { ...basePattern, id: 51, sponsor: 'Shorty', text_template: 'Short template' },
      { ...basePattern, id: 52, sponsor: 'Longy', text_template: 'z'.repeat(90) },
    ]);
    renderPage();
    expect(await screen.findAllByText('Short template')).toHaveLength(2);
    expect(screen.queryByText('Short template...')).toBeNull();
    expect(screen.getByText(`${'z'.repeat(80)}...`)).toBeDefined();
    expect(screen.getByText(`${'z'.repeat(60)}...`)).toBeDefined();
  });

  it('shows neither while the switch is on', async () => {
    mockSyncStatus.mockResolvedValueOnce({ communityPatternsMatchingEnabled: true, lastRun: null });
    mockGetPatterns.mockResolvedValueOnce([community(1, 0)]);
    renderPage();
    await screen.findAllByText('Acme');
    expect(screen.queryByText(/is off, so synced patterns are not matched/)).toBeNull();
    expect(screen.queryByText('Not used')).toBeNull();
  });
});

describe('PatternsPage header', () => {
  it('has no sync button even when a last run exists', async () => {
    mockSyncStatus.mockResolvedValueOnce({ communityPatternsMatchingEnabled: true, lastRun: '2026-11-30T03:00:00Z' });
    mockGetPatterns.mockResolvedValueOnce([]);
    renderPage();
    await screen.findByRole('button', { name: 'Import' });
    expect(screen.queryByRole('button', { name: /Synced/ })).toBeNull();
  });
});

describe('PatternsPage Share to AdSieve button', () => {
  it('sits beside Import and Export and runs Check readiness when contributing', async () => {
    mockSyncStatus.mockResolvedValue({ consent: 'contribute', communityPatternsMatchingEnabled: true });
    mockGetPatterns.mockResolvedValueOnce([{ ...basePattern, id: 3, sponsor: 'Acme' }]);
    mockPreview.mockResolvedValue({
      ready: [3], warnings: [], rejected: [], tiers: [{ id: 3, allowed: ['show'], narrowest: 'show' }], ready_count: 1, warning_count: 0,
      rejected_count: 0, omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, pattern_count: 1, submissions: [], dedupe: [],
    });
    renderPage();
    const buttons = (await screen.findAllByRole('button', { name: /^(Import|Export|Share to AdSieve)$/ })).map((b) => b.getAttribute('aria-label') ?? b.textContent);
    expect(buttons).toEqual(['Import', 'Export', 'Share to AdSieve']);
    await waitFor(() => expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
    expect(await screen.findByRole('button', { name: 'Submit to AdSieve' })).toBeDefined();
    expect(mockPreview).toHaveBeenCalledWith([3], undefined);
    expect(screen.getByRole('dialog', { name: 'Share to AdSieve' })).toBeDefined();
    expect(screen.getByRole('button', { name: 'Share to AdSieve' }).textContent).toBe('Share');
  });

  it.each([
    ['receive', 'Your instance is set to receive only.'],
    [null, 'Your instance has not chosen whether to use AdSieve yet.'],
    ['neither', 'AdSieve is off on this instance.'],
  ])('explains the %s state and offers the AdSieve settings', async (consent, sentence) => {
    mockSyncStatus.mockResolvedValue({ consent, communityPatternsMatchingEnabled: true });
    mockGetPatterns.mockResolvedValueOnce([]);
    renderPage();
    await waitFor(() => expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
    const dialog = await screen.findByRole('dialog', { name: 'Share to AdSieve' });
    expect(within(dialog).getByText('Sharing sends patterns you choose to the AdSieve server so other MinusPod instances can use them.')).toBeDefined();
    expect(within(dialog).getByText(sentence)).toBeDefined();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog', { name: 'Share to AdSieve' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Share to AdSieve' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Open AdSieve settings' }));
    expect(screen.getByTestId('loc').getAttribute('data-path')).toBe('/settings#adsieve');
  });

  it('is disabled while the AdSieve settings load and when they cannot be read', async () => {
    mockSyncStatus.mockReturnValueOnce(new Promise(() => {}));
    mockGetPatterns.mockResolvedValueOnce([]);
    const { unmount } = renderPage();
    const pending = await screen.findByRole('button', { name: 'Share to AdSieve' });
    expect((pending as HTMLButtonElement).disabled).toBe(true);
    unmount();
    mockSyncStatus.mockRejectedValueOnce(new Error('boom'));
    mockGetPatterns.mockResolvedValueOnce([]);
    renderPage();
    await waitFor(() => expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).title).toBe('Could not check AdSieve settings.'));
    expect((screen.getByRole('button', { name: 'Share to AdSieve' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('PatternsPage cleanup tab', () => {
  it('lists the tabs in order with Sponsors last', async () => {
    renderPage();
    await screen.findByRole('tab', { name: 'Patterns' });
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual([
      'Patterns', 'Detected ads', 'Ad review', 'Cleanup', 'Sponsors',
    ]);
  });

  it('shows the pending count on the Cleanup tab', async () => {
    mockCleanupStatus.mockResolvedValueOnce({ pending: { total: 3, byKind: { trim: 3 } } });
    renderPage();
    const tab = await screen.findByRole('tab', { name: /Cleanup/ });
    await waitFor(() => expect(tab.textContent).toBe('Cleanup3'));
    expect(tab.getAttribute('aria-label')).toBe('Cleanup, 3 pending');
  });

  it('counts sponsor name suggestions in the cleanup badge', async () => {
    mockCleanupStatus.mockResolvedValueOnce({
      pending: { total: 3, byKind: { trim: 3 } }, sponsorPending: { total: 2, byKind: { sponsor_merge: 2 } },
    });
    renderPage();
    const tab = await screen.findByRole('tab', { name: /Cleanup/ });
    await waitFor(() => expect(tab.getAttribute('aria-label')).toBe('Cleanup, 5 pending'));
  });

  it('does not refetch the cleanup badge status on every visit to the page', async () => {
    mockCleanupStatus.mockClear();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const mount = () => render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/patterns']}>
          <PatternsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const first = mount();
    await screen.findByRole('tab', { name: 'Patterns' });
    expect(mockCleanupStatus).toHaveBeenCalledTimes(1);
    first.unmount();

    mount();
    await screen.findByRole('tab', { name: 'Patterns' });
    expect(mockCleanupStatus).toHaveBeenCalledTimes(1);
  });

  it('opens the cleanup tab from the url and loads suggestions', async () => {
    renderPage('/patterns?tab=cleanup');
    const tab = await screen.findByRole('tab', { name: /Cleanup/ });
    expect(tab.getAttribute('aria-selected')).toBe('true');
    await waitFor(() => expect(mockCleanupSuggestions).toHaveBeenCalled());
  });
});

describe('PatternsPage platform scope', () => {
  it('shows an Ad platform stat tile and filter option and requests that scope', async () => {
    renderPage('/patterns?scope=platform');
    const tiles = await screen.findByRole('region', { name: 'Pattern statistics' });
    expect(within(tiles).getByText('Ad platform').parentElement?.textContent).toContain('4');
    const select = await screen.findByLabelText('Scope') as HTMLSelectElement;
    expect(select.value).toBe('platform');
    expect(Array.from(select.options).map((o) => o.text)).toContain('Ad platform');
    await waitFor(() => expect(mockGetPatterns).toHaveBeenCalledWith(expect.objectContaining({ scope: 'platform' })));
  });
});

describe('PatternsPage category filter', () => {
  function pattern(id: number, category: string | null, sponsor: string) {
    return {
      id, scope: 'global', network_id: null, podcast_id: null,
      dai_platform: null, text_template: 'x'.repeat(60),
      intro_variants: '[]', outro_variants: '[]', sponsor,
      confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
      created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
      is_active: true, disabled_at: null, disabled_reason: null,
      category,
    };
  }

  function seed() {
    mockGetPatterns.mockResolvedValue([
      pattern(1, 'sponsor', 'Acme'),
      pattern(2, 'cross_promo', 'Beta Co'),
      pattern(3, null, 'Gamma Co'),
    ]);
  }

  it('narrows the list to one category', async () => {
    seed();
    renderPage();
    const user = userEvent.setup();
    await screen.findAllByText('Beta Co');
    await user.selectOptions(screen.getByLabelText('Category'), 'cross_promo');
    expect(await screen.findAllByText('Beta Co')).not.toHaveLength(0);
    expect(screen.queryByText('Acme')).toBeNull();
    expect(screen.queryByText('Gamma Co')).toBeNull();
  });

  it('uncategorized shows only patterns with no category', async () => {
    seed();
    renderPage();
    const user = userEvent.setup();
    await screen.findAllByText('Gamma Co');
    await user.selectOptions(screen.getByLabelText('Category'), 'none');
    expect(await screen.findAllByText('Gamma Co')).not.toHaveLength(0);
    expect(screen.queryByText('Acme')).toBeNull();
    expect(screen.queryByText('Beta Co')).toBeNull();
  });

  it('all categories keeps every pattern', async () => {
    seed();
    renderPage();
    await screen.findAllByText('Acme');
    expect(screen.queryAllByText('Beta Co')).not.toHaveLength(0);
    expect(screen.queryAllByText('Gamma Co')).not.toHaveLength(0);
  });
});

describe('PatternsPage audio column', () => {
  function audioPattern(id: number, audio?: Record<string, unknown>) {
    return {
      id, scope: 'global', network_id: null, podcast_id: null,
      dai_platform: null, text_template: 'x'.repeat(60),
      intro_variants: '[]', outro_variants: '[]', sponsor: `Sponsor ${id}`,
      confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
      created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null,
      is_active: true, disabled_at: null, disabled_reason: null,
      ...(audio ? { audio } : {}),
    };
  }

  it('shows the four audio states in the table', async () => {
    mockGetPatterns.mockResolvedValue([
      audioPattern(1, { state: 'active', available: true, matchCount: 4, meanSimilarity: 0.912 }),
      audioPattern(2, { state: 'off', available: true, matchCount: 4, meanSimilarity: 0.9 }),
      audioPattern(3, { state: 'active', available: false, matchCount: 4, meanSimilarity: 0.9 }),
      audioPattern(4, { state: 'none', available: false, matchCount: 0, meanSimilarity: null }),
    ]);
    renderPage();
    const table = await screen.findByRole('table');
    await within(table).findByText('91% match');
    const rows = within(table).getAllByRole('row').slice(1);
    const cell = (row: number) => within(rows[row]).getAllByRole('cell')[5].textContent;
    expect(cell(0)).toBe('91% match');
    expect(cell(1)).toBe('Audio off');
    expect(cell(2)).toBe('No source audio');
    expect(cell(3)).toBe('No audio');
    expect(within(table).getByRole('columnheader', { name: 'Audio' })).toBeDefined();
  });

  afterEach(() => vi.unstubAllGlobals());

  it('renders every column, Created included, in the table', async () => {
    mockGetPatterns.mockResolvedValue([audioPattern(1)]);
    renderPage();
    const table = await screen.findByRole('table');
    await within(table).findAllByText('Sponsor 1');
    expect(within(table).getAllByRole('columnheader')).toHaveLength(12);
    expect(within(table).getByRole('columnheader', { name: 'Created' })).toBeDefined();
    expect(within(table).getAllByRole('columnheader')[2].textContent).toBe('Source');
    expect(within(table).getAllByRole('row')[1].querySelectorAll('td')).toHaveLength(12);
    expect(table.querySelectorAll('col')).toHaveLength(12);
  });

  it('keeps full header names for shortened labels and shows dates as Mon/DD/YY with the full time in the title', async () => {
    mockGetPatterns.mockResolvedValue([{ ...audioPattern(1), created_at: '2026-11-04T15:30:00' }]);
    renderPage();
    const table = await screen.findByRole('table');
    await within(table).findAllByText('Sponsor 1');
    expect(within(table).getByRole('button', { name: 'False positives' })).toBeDefined();
    const created = within(table).getByText('Nov/04/26');
    expect(created.getAttribute('title')).toMatch(/2026/);
    const headers = within(table).getAllByRole('columnheader');
    const lastMatchedCol = headers.findIndex((h) => h.textContent === 'Last matched');
    expect(lastMatchedCol).toBeGreaterThan(-1);
    expect(within(table).getAllByRole('row')[1].querySelectorAll('td')[lastMatchedCol].textContent).toBe('-');
  });

  it('leaves the Sponsor column unsized so it takes the spare width', async () => {
    mockGetPatterns.mockResolvedValue([audioPattern(1)]);
    renderPage();
    const table = await screen.findByRole('table');
    await within(table).findAllByText('Sponsor 1');
    const cols = [...table.querySelectorAll('col')];
    expect(cols[3].className).toBe('');
    expect(cols.filter((c) => c.className === '')).toHaveLength(1);
  });

  it('spans the empty-state cell over every column', async () => {
    mockGetPatterns.mockResolvedValue([]);
    renderPage();
    const table = await screen.findByRole('table');
    expect((await within(table).findByText('No patterns yet.')).getAttribute('colspan')).toBe('12');
  });

  it('sorts the card layout by Created through the Sort by control', async () => {
    mockGetPatterns.mockResolvedValue([
      { ...audioPattern(1), created_at: '2026-01-01T00:00:00Z' },
      { ...audioPattern(2), created_at: '2026-03-01T00:00:00Z' },
    ]);
    renderPage('/patterns?sort=created_at&dir=asc');
    const table = await screen.findByRole('table');
    await within(table).findAllByText('Sponsor 1');
    expect(screen.getByLabelText('Sort by')).toHaveProperty('value', 'created_at');
    expect(screen.getByRole('button', { name: 'Ascending' })).toBeDefined();
    const ids = within(table).getAllByRole('row').slice(1).map((r) => within(r).getAllByRole('cell')[0].textContent);
    expect(ids).toEqual(['#1', '#2']);
  });

  it('labels active audio with no matches and a pattern without the field', async () => {
    mockGetPatterns.mockResolvedValue([
      audioPattern(1, { state: 'active', available: true, matchCount: 0, meanSimilarity: null }),
      audioPattern(2),
    ]);
    renderPage();
    const table = await screen.findByRole('table');
    await within(table).findAllByText('Sponsor 1');
    const rows = within(table).getAllByRole('row').slice(1);
    expect(within(rows[0]).getAllByRole('cell')[5].textContent).toBe('No matches');
    expect(within(rows[1]).getAllByRole('cell')[5].textContent).toBe('No audio');
  });

  it('shows the audio state on the phone card', async () => {
    mockGetPatterns.mockResolvedValue([
      audioPattern(1, { state: 'active', available: true, matchCount: 4, meanSimilarity: 0.912 }),
    ]);
    renderPage();
    expect(await screen.findByTestId('pattern-card-audio-1')).toHaveProperty('textContent', 'Audio: 91% match');
  });

  it('puts the category select and the created date on the phone card without opening the dialog', async () => {
    mockGetPatterns.mockResolvedValue([audioPattern(1, { state: 'none', available: false, matchCount: 0, meanSimilarity: null })]);
    renderPage();
    const card = (await screen.findByTestId('pattern-card-audio-1')).parentElement as HTMLElement;
    const select = within(card).getByLabelText('Category for pattern 1');
    expect(within(card).getByText(/^Created:/)).toBeDefined();
    fireEvent.click(select);
    expect(screen.queryByRole('dialog', { name: 'Pattern details' })).toBeNull();
  });
});

describe('PatternsPage audio filter', () => {
  function row(id: number, state?: string) {
    return {
      id, scope: 'global', network_id: null, podcast_id: null,
      dai_platform: null, text_template: 'x'.repeat(60),
      intro_variants: '[]', outro_variants: '[]', sponsor: `Sponsor ${String(id).padStart(2, '0')}`,
      confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
      created_at: `2026-01-${String(id).padStart(2, '0')}T00:00:00Z`, created_from_episode_id: null,
      is_active: true, disabled_at: null, disabled_reason: null, category: null,
      ...(state ? { audio: { state, available: true, matchCount: 0, meanSimilarity: null } } : {}),
    };
  }
  const seed = () => mockGetPatterns.mockResolvedValue([
    row(1, 'active'), row(2, 'off'), row(3, 'none'), row(4),
  ]);
  const shown = () => [1, 2, 3, 4].filter((n) => screen.queryAllByText(`Sponsor 0${n}`).length > 0);

  it.each([
    ['all', [1, 2, 3, 4]],
    ['has', [1, 2]],
    ['on', [1]],
    ['off', [2]],
    ['none', [3, 4]],
  ])('filters by %s', async (value, expected) => {
    seed();
    renderPage();
    await screen.findAllByText('Sponsor 01');
    await userEvent.selectOptions(screen.getByLabelText('Audio'), value);
    await waitFor(() => expect(shown()).toEqual(expected));
  });

  it('restores the filter from the URL and writes it back', async () => {
    seed();
    renderPage('/patterns?audio=off');
    await screen.findAllByText('Sponsor 02');
    expect(shown()).toEqual([2]);
    expect((screen.getByLabelText('Audio') as HTMLSelectElement).value).toBe('off');
    await userEvent.selectOptions(screen.getByLabelText('Audio'), 'none');
    expect(screen.getByTestId('loc').textContent).toContain('audio=none');
  });

  it('falls back to All for an unknown value', async () => {
    seed();
    renderPage('/patterns?audio=bogus');
    await screen.findAllByText('Sponsor 01');
    expect((screen.getByLabelText('Audio') as HTMLSelectElement).value).toBe('all');
    expect(shown()).toEqual([1, 2, 3, 4]);
  });

  it('shows the empty state when nothing matches', async () => {
    mockGetPatterns.mockResolvedValue([row(1, 'active')]);
    renderPage('/patterns?audio=off');
    expect((await screen.findAllByText('No patterns match these filters.')).length).toBeGreaterThan(0);
  });

  it('returns to the first page when the filter changes', async () => {
    mockGetPatterns.mockResolvedValue(Array.from({ length: 25 }, (_, i) => row(i + 1, 'active')));
    renderPage('/patterns?page=2&sort=id&dir=asc');
    await screen.findAllByText('Sponsor 25');
    await userEvent.selectOptions(screen.getByLabelText('Audio'), 'on');
    expect((await screen.findAllByText('Sponsor 01')).length).toBeGreaterThan(0);
    expect(screen.getByTestId('loc').textContent).not.toContain('page=2');
  });
});

describe('PatternsPage detected ads tab', () => {
  it('switches to the detected ads tab and requests cut detections', async () => {
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Detected ads' }));
    await waitFor(() => expect(mockGetDetections).toHaveBeenCalled());
    expect(mockGetDetections.mock.lastCall?.[0]).toMatchObject({ status: 'accepted' });
  });

  it('opens the detected ads tab from the url', async () => {
    renderPage('/patterns?tab=detected-ads');
    const tab = await screen.findByRole('tab', { name: 'Detected ads' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
  });

  it('falls back to patterns for an unknown tab param', async () => {
    renderPage('/patterns?tab=banana');
    const tab = await screen.findByRole('tab', { name: 'Patterns' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
  });
});

describe('PatternsPage loading state', () => {
  it('shows a layout skeleton while loading, not a page spinner', () => {
    mockGetPatterns.mockReturnValueOnce(new Promise(() => {}));
    renderPage();
    expect(screen.getByTestId('skeleton-rows')).toBeDefined();
  });
});

describe('PatternsPage list state in the URL', () => {
  const many = (count: number) => Array.from({ length: count }, (_, i) => {
    const id = i + 1;
    return {
      id, scope: 'global', network_id: null, podcast_id: null,
      dai_platform: null, text_template: 'x'.repeat(60),
      intro_variants: '[]', outro_variants: '[]', sponsor: `Sponsor ${String(id).padStart(2, '0')}`,
      confirmation_count: 0, false_positive_count: 0, last_matched_at: null,
      created_at: `2026-01-${String(id).padStart(2, '0')}T00:00:00Z`, created_from_episode_id: null,
      is_active: true, disabled_at: null, disabled_reason: null, category: null,
    };
  });

  it('shows the second page for ?page=2', async () => {
    mockGetPatterns.mockResolvedValue(many(25));
    renderPage('/patterns?page=2&sort=id&dir=asc');
    expect((await screen.findAllByText('Sponsor 25')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Sponsor 01')).toBeNull();
  });

  it('returns to the first page when a filter changes', async () => {
    mockGetPatterns.mockResolvedValue(many(25));
    renderPage('/patterns?page=2&sort=id&dir=asc');
    await screen.findAllByText('Sponsor 25');
    await userEvent.selectOptions(screen.getByLabelText('Origin'), 'auto');
    expect((await screen.findAllByText('Sponsor 01')).length).toBeGreaterThan(0);
  });
});

describe('PatternsPage search across tabs', () => {
  afterEach(() => vi.useRealTimers());

  it('does not carry the patterns search into another tab after a tab switch', async () => {
    renderPage('/patterns');
    const box = await screen.findByPlaceholderText(/search by sponsor/i);
    vi.useFakeTimers();
    fireEvent.change(box, { target: { value: 'foo' } });
    fireEvent.click(screen.getByRole('tab', { name: 'Ad review' }));
    mockGetDetections.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(screen.getByTestId('loc').textContent).toBe('?tab=ad-review');
    for (const [params] of mockGetDetections.mock.calls) {
      expect(JSON.stringify(params)).not.toContain('foo');
    }
  });
});

describe('PatternsPage untrusted markup', () => {
  it('shows pattern rows with markup in the text and sponsor as literal text', async () => {
    mockGetPatterns.mockResolvedValueOnce([
      { ...basePattern, id: 7, sponsor: `Acme ${MARKUP}`, text_template: MARKUP_LONG },
    ]);
    renderPage();
    await screen.findAllByText(/Acme/);
    expectLiteralMarkup();
  });
});

describe('PatternsPage search ranking', () => {
  const listed = [
    { ...basePattern, id: 1, sponsor: 'Example Co', text_template: 'an acme offer '.repeat(5), created_at: '2026-12-07T00:00:00Z' },
    { ...basePattern, id: 2, sponsor: 'Acme', created_at: '2026-11-07T00:00:00Z' },
    { ...basePattern, id: 3, sponsor: 'Acmeco', created_at: '2026-11-30T00:00:00Z' },
    { ...basePattern, id: 4, sponsor: 'Ink', created_at: '2026-10-01T00:00:00Z' },
  ];

  // Row order by pattern id; the card and table layouts both render, so ids repeat.
  const shownIds = () => [...new Set(
    screen.getAllByRole('button', { name: /^View pattern \d+:/ })
      .map((b) => Number(/pattern (\d+):/.exec(b.getAttribute('aria-label') ?? '')![1])),
  )];

  async function search(text: string) {
    mockGetPatterns.mockResolvedValue(listed);
    const user = userEvent.setup();
    renderPage();
    await screen.findAllByRole('button', { name: /^View pattern 1:/ });
    await user.type(screen.getByLabelText('Search patterns'), text);
  }

  it('lists the exact sponsor, then the prefix, then the text-only match', async () => {
    await search('acme');
    await waitFor(() => expect(shownIds()).toEqual([2, 3, 1]));
  });

  it('finds a sponsor spelled with a capital i from a lowercase L query', async () => {
    await search('lnk');
    await waitFor(() => expect(shownIds()).toEqual([4]));
  });

  it('treats a digits-only search as literal, so id 1 is the only hit and no l-containing sponsor matches', async () => {
    await search('1');
    await waitFor(() => expect(shownIds()).toEqual([1]));
  });

  it('keeps the unfiltered order for a whitespace-only search', async () => {
    await search('   ');
    expect(shownIds()).toEqual([1, 3, 2, 4]);
  });
});
