import { MemoryRouter } from 'react-router';
/**
 * Loading-state test for the Sponsors page: the wait shows content-shaped
 * placeholders rather than a page spinner.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { Sponsor } from '../api/types';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SponsorsSection } from './SponsorsPage';
import { MARKUP, expectLiteralMarkup } from '../test/untrustedMarkup';

const mockGetSponsors = vi.fn();
const mockGetNetwork = vi.fn();

vi.mock('../api/sponsors', () => ({
  getSponsors: (...a: unknown[]) => mockGetSponsors(...a),
  deleteSponsor: vi.fn(),
  addSponsor: vi.fn(),
  updateSponsor: vi.fn(),
}));

vi.mock('../api/community', () => ({
}));

vi.mock('../api/communityNetwork', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/communityNetwork')>()),
  getNetworkSponsors: (...a: unknown[]) => mockGetNetwork(...a),
}));

function renderPage(entry = '/') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}><SponsorsSection /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('SponsorsPage loading placeholder', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSponsors.mockResolvedValue([]);
  });

  it('shows filter-card and row skeletons while the sponsor query is pending', () => {
    mockGetSponsors.mockReturnValueOnce(new Promise(() => {}));
    renderPage();
    expect(screen.getByTestId('skeleton-filter-card')).toBeTruthy();
    expect(screen.getByTestId('skeleton-rows')).toBeTruthy();
    expect(screen.queryByTestId('skeleton-page-header')).toBeNull();
  });

  it('drops the skeletons once the sponsors land', async () => {
    renderPage();
    await screen.findByPlaceholderText('Search by name, alias, category...');
    expect(screen.queryByTestId('skeleton-rows')).toBeNull();
    expect(screen.queryByTestId('skeleton-filter-card')).toBeNull();
  });
});

describe('SponsorsPage cards', () => {
  it('renders every card with the same five lines, placeholders for missing aliases and category', async () => {
    mockGetSponsors.mockResolvedValue([
      { id: 1, name: 'Acme', aliases: ['Acme Co'], category: 'Software', segment_category: 'sponsor', common_ctas: [], is_active: true,
        pattern_count: 2, last_matched_at: null, created_at: '2026-01-01T00:00:00Z' },
      { id: 2, name: 'Widgetco', aliases: [], category: null, segment_category: null, common_ctas: [], is_active: false,
        pattern_count: 0, last_matched_at: null, created_at: '2026-01-01T00:00:00Z' },
    ]);
    renderPage();
    await screen.findAllByText('Widgetco');
    const cards = screen.getAllByTestId('sponsor-card');
    expect(cards).toHaveLength(2);
    for (const card of cards) {
      expect(card.className).toContain('row-span-5');
      expect(card.children).toHaveLength(5);
    }
    expect(cards[1].children[1].textContent).toBe('-');
    expect(cards[1].children[2].textContent).toBe('-');
  });
});

describe('SponsorsPage list state in the URL', () => {
  const sponsor = (n: number): Sponsor => ({
    id: n, name: `Sponsor ${String(n).padStart(2, '0')}`, aliases: [], category: null,
    segment_category: null, common_ctas: [], is_active: true, pattern_count: 0,
    last_matched_at: null, created_at: '2026-01-01T00:00:00Z',
  });

  beforeEach(() => {
    mockGetSponsors.mockResolvedValue(Array.from({ length: 25 }, (_, i) => sponsor(i + 1)));
  });

  it('shows the second page for ?page=2', async () => {
    renderPage('/?page=2');
    expect((await screen.findAllByText('Sponsor 25')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Sponsor 01')).toBeNull();
  });

  it('returns to the first page when a filter changes', async () => {
    renderPage('/?page=2');
    await screen.findAllByText('Sponsor 25');
    await userEvent.click(screen.getByRole('checkbox', { name: /show inactive/i }));
    expect((await screen.findAllByText('Sponsor 01')).length).toBeGreaterThan(0);
  });

  it('returns to the first page when the search applies', async () => {
    renderPage('/?page=2');
    await screen.findAllByText('Sponsor 25');
    await userEvent.type(screen.getByPlaceholderText('Search by name, alias, category...'), 'Sponsor 0');
    await waitFor(() => expect(screen.getAllByText('Sponsor 01').length).toBeGreaterThan(0));
    expect(screen.queryByText('Sponsor 25')).toBeNull();
  });

  it('matches a name or alias spelled with look-alike letters, but not the category', async () => {
    const row = (id: number, name: string, aliases: string[], category: string | null): Sponsor => ({
      ...sponsor(id), name, aliases, category,
    });
    mockGetSponsors.mockResolvedValue([
      row(1, 'Ink', [], null), row(2, 'Acme', ['Inkwell'], null),
      row(3, 'Example Co', [], 'Ink goods'), row(4, 'Widgetco', [], null),
    ]);
    renderPage('/?q=lnk');
    await screen.findAllByText('Ink');
    expect(screen.getAllByText('Acme').length).toBeGreaterThan(0);
    expect(screen.queryByText('Example Co')).toBeNull();
    expect(screen.queryByText('Widgetco')).toBeNull();
  });

  it('ignores a leftover ?tag= parameter and has no tag filter', async () => {
    renderPage('/?tag=business');
    expect((await screen.findAllByText('Sponsor 01')).length).toBeGreaterThan(0);
    expect(screen.queryByLabelText('Tag')).toBeNull();
  });

  it('restores the sort from the URL', async () => {
    renderPage('/?sort=name&dir=desc');
    await screen.findAllByText('Sponsor 25');
    expect(screen.queryByText('Sponsor 01')).toBeNull();
  });
});

describe('SponsorsPage card layout', () => {
  it('offers the table sort fields and the category and created date on each card', async () => {
    mockGetSponsors.mockResolvedValue([{
      id: 1, name: 'Acme', aliases: [], category: 'Consumer goods', segment_category: null, common_ctas: [],
      is_active: true, pattern_count: 3, last_matched_at: null, created_at: '2026-01-01T00:00:00Z',
    }]);
    renderPage('/?sort=created_at&dir=asc');
    await screen.findAllByText('Acme');
    const sort = screen.getByLabelText('Sort by') as HTMLSelectElement;
    expect([...sort.options].map((o) => o.text)).toEqual(['Name', 'Category', 'Patterns', 'Created', 'Last matched']);
    expect(sort.value).toBe('created_at');
    expect(screen.getAllByText('Consumer goods').length).toBeGreaterThan(0);
    expect(screen.getByText(/^created /)).toBeTruthy();
  });
});

describe('SponsorsPage untrusted markup', () => {
  it('shows a sponsor name and aliases as literal text', async () => {
    mockGetSponsors.mockResolvedValue([{
      id: 1, name: `Acme ${MARKUP}`, aliases: ['Alias <u id="injected-alias">x</u>', 'Plain'], category: null,
      segment_category: null, common_ctas: [], is_active: true, pattern_count: 0,
      last_matched_at: null, created_at: '2026-01-01T00:00:00Z',
    }]);
    renderPage();
    await screen.findAllByText(/Acme/);
    expectLiteralMarkup();
    expect(document.querySelector('#injected-alias')).toBeNull();
    expect(document.body.textContent).toContain('<u id="injected-alias">x</u>');
  });
});

describe('SponsorsPage Source filter', () => {
  const local = (id: number, name: string, aliases: string[] = [], over: Partial<Sponsor> = {}): Sponsor => ({
    id, name, aliases, category: null, segment_category: null, common_ctas: [], is_active: true,
    pattern_count: 2, last_matched_at: null, created_at: '2026-01-01T00:00:00Z', ...over,
  });
  const net = (name: string, over: Record<string, unknown> = {}) => ({ name, aliases: [], patterns: 9, seed: false, local: false, ...over });
  const okList = (sponsors: unknown[]) => ({ status: 'ok', fetchedAt: '2026-12-01T00:00:00Z', sponsors });
  const sourceSelect = () => screen.getByRole('combobox', { name: 'Source' }) as HTMLSelectElement;

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSponsors.mockResolvedValue([local(1, 'Acme', ['Acme Co']), local(2, 'Widgetco')]);
    mockGetNetwork.mockResolvedValue(okList([
      net('Acme', { aliases: ['Acme Co'], localSponsorId: 1, patterns: 14 }), net('Example Co', { patterns: 5 }), net('Ink', { aliases: ['Inkwell'] }),
    ]));
  });

  it('defaults to Local, lists today\'s rows and never asks for the network list', async () => {
    renderPage();
    await screen.findAllByText('Widgetco');
    expect(sourceSelect().value).toBe('local');
    expect([...sourceSelect().options].map((o) => o.textContent)).toEqual(['All', 'Local', 'AdSieve']);
    expect(screen.getAllByTestId('sponsor-card')).toHaveLength(2);
    expect(screen.queryByTestId('network-sponsor-card')).toBeNull();
    expect(screen.queryByText('Also on AdSieve')).toBeNull();
    expect(mockGetNetwork).not.toHaveBeenCalled();
    expect(screen.getByText('2 sponsors')).toBeTruthy();
  });

  it('shows AdSieve rows read only: badge, name, aliases, count and no mutating control', async () => {
    renderPage('/?source=adsieve');
    await screen.findAllByText('Example Co');
    const cards = screen.getAllByTestId('network-sponsor-card');
    expect(cards).toHaveLength(3);
    expect(screen.queryByTestId('sponsor-card')).toBeNull();
    for (const card of cards) {
      expect(card.children).toHaveLength(5);
      expect(card.className).toContain('row-span-5');
      expect(within(card).getByText('AdSieve')).toBeTruthy();
      expect(within(card).queryAllByRole('button')).toHaveLength(0);
      expect(within(card).queryAllByRole('checkbox')).toHaveLength(0);
    }
    expect(within(cards[1]).getByText('Example Co')).toBeTruthy();
    expect(within(cards[1]).getByText('5 patterns on AdSieve')).toBeTruthy();
    expect(screen.getAllByText('Inkwell').length).toBeGreaterThan(0);
    expect(screen.getByText('3 AdSieve sponsors')).toBeTruthy();
    expect(screen.queryByRole('checkbox', { name: /show inactive/i })).toBeNull();
    expect(screen.queryAllByRole('button', { name: /^(Edit|Delete)$/ })).toHaveLength(0);
  });

  it('lists a sponsor on both sides once, as the local row with an indicator', async () => {
    renderPage('/?source=all');
    await screen.findAllByText('Example Co');
    expect(screen.getAllByTestId('sponsor-card')).toHaveLength(2);
    expect(screen.getAllByTestId('network-sponsor-card')).toHaveLength(2);
    expect(screen.getAllByText('Acme')).toHaveLength(2);
    expect(screen.getAllByText('Also on AdSieve').length).toBeGreaterThan(0);
    const acme = screen.getAllByTestId('sponsor-card')[0];
    expect(within(acme).getByText('Also on AdSieve')).toBeTruthy();
    expect(within(acme).getByRole('button', { name: 'Edit' })).toBeTruthy();
    expect(screen.getByText('4 sponsors (2 local, 2 only on AdSieve)')).toBeTruthy();
  });

  it('keeps the AdSieve row of a local sponsor that Show inactive hides', async () => {
    mockGetSponsors.mockImplementation((inactive: boolean) => Promise.resolve(inactive ? [local(1, 'Acme', ['Acme Co'], { is_active: false })] : []));
    renderPage('/?source=all');
    await screen.findAllByText('Example Co');
    expect(screen.queryByTestId('sponsor-card')).toBeNull();
    expect(screen.getAllByTestId('network-sponsor-card')).toHaveLength(3);
  });

  it('trusts localSponsorId over spelling: a differently spelled network name still folds into the local row', async () => {
    mockGetNetwork.mockResolvedValue(okList([net('ACME Incorporated', { localSponsorId: 1 }), net('Acme', { localSponsorId: null })]));
    renderPage('/?source=all');
    await screen.findAllByText('Widgetco');
    await waitFor(() => expect(screen.getAllByTestId('network-sponsor-card')).toHaveLength(1));
    expect(screen.queryByText('ACME Incorporated')).toBeNull();
    expect(within(screen.getAllByTestId('network-sponsor-card')[0]).getByText('Acme')).toBeTruthy();
    expect(within(screen.getAllByTestId('sponsor-card')[0]).getByText('Also on AdSieve')).toBeTruthy();
  });

  it('folds two network sponsors that point at one local id into that row', async () => {
    mockGetNetwork.mockResolvedValue(okList([net('Acme', { localSponsorId: 1 }), net('Acme Co', { localSponsorId: 1 }), net('Ink')]));
    renderPage('/?source=all');
    await screen.findAllByText('Ink');
    expect(screen.getAllByTestId('network-sponsor-card')).toHaveLength(1);
    expect(screen.getAllByText('Also on AdSieve')).toHaveLength(2);
    expect(screen.getByText('3 sponsors (2 local, 1 only on AdSieve)')).toBeTruthy();
  });

  it('does not fetch local sponsors under AdSieve, and fetches them on switching back', async () => {
    renderPage('/?source=adsieve');
    await screen.findAllByText('Example Co');
    expect(mockGetSponsors).not.toHaveBeenCalled();
    await userEvent.selectOptions(sourceSelect(), 'all');
    await screen.findAllByText('Widgetco');
    expect(mockGetSponsors).toHaveBeenCalledTimes(1);
  });

  it('searches both kinds with the shared look-alike matcher', async () => {
    renderPage('/?source=all&q=lnk');
    await screen.findAllByText('Inkwell');
    expect(screen.getAllByTestId('network-sponsor-card')).toHaveLength(1);
    expect(screen.queryByTestId('sponsor-card')).toBeNull();
    cleanup();
    renderPage('/?source=all&q=acme');
    await screen.findAllByText('Acme Co');
    expect(screen.getAllByTestId('sponsor-card')).toHaveLength(1);
    expect(screen.queryByTestId('network-sponsor-card')).toBeNull();
  });

  it('sorts network rows by name and by pattern count among local rows', async () => {
    renderPage('/?source=all&sort=pattern_count&dir=desc');
    await screen.findAllByText('Example Co');
    const names = [...screen.getAllByTestId(/sponsor-card/)].map((c) => c.children[0].textContent);
    expect(names[0]).toContain('Ink');
    expect(names[names.length - 1]).toContain('Widgetco');
  });

  it('writes the source to the URL and drops the page', async () => {
    renderPage('/?page=2');
    await screen.findAllByText('Widgetco');
    await userEvent.selectOptions(sourceSelect(), 'adsieve');
    expect((await screen.findAllByText('Example Co')).length).toBeGreaterThan(0);
    expect(sourceSelect().value).toBe('adsieve');
  });

  it.each([
    ['sync_off', 'AdSieve sync is off, so the AdSieve sponsor list is not available.'],
    ['not_fetched', 'The AdSieve sponsor list has not been fetched yet. It arrives with the next sync.'],
  ])('explains %s in plain text without error styling', async (status, text) => {
    mockGetNetwork.mockResolvedValue({ status, fetchedAt: null, sponsors: [] });
    renderPage('/?source=adsieve');
    const note = await screen.findByText(text, { exact: false });
    expect(note.className).not.toContain('destructive');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByTestId('network-sponsor-card')).toBeNull();
    expect(sourceSelect().value).toBe('adsieve');
  });

  it('keeps local rows beside the note in All when the list is unavailable', async () => {
    mockGetNetwork.mockResolvedValue({ status: 'sync_off', fetchedAt: null, sponsors: [] });
    renderPage('/?source=all');
    await screen.findAllByText('Widgetco');
    expect(screen.getByText(/AdSieve sync is off/)).toBeTruthy();
    expect(screen.getAllByTestId('sponsor-card')).toHaveLength(2);
    expect(screen.getByText('2 sponsors')).toBeTruthy();
  });

  it('shows a failed AdSieve request as an error for that part only, with a retry', async () => {
    mockGetNetwork.mockRejectedValueOnce(new Error('boom'));
    renderPage('/?source=all');
    expect(await screen.findByText('Could not load the AdSieve sponsor list.')).toBeTruthy();
    expect(screen.getAllByTestId('sponsor-card')).toHaveLength(2);
    await userEvent.click(screen.getByRole('button', { name: 'Retry AdSieve sponsor list' }));
    expect((await screen.findAllByText('Example Co')).length).toBeGreaterThan(0);
  });

  it('shows AdSieve rows when the local list fails to load', async () => {
    mockGetSponsors.mockRejectedValue(new Error('boom'));
    renderPage('/?source=all');
    expect(await screen.findByText('Could not load your sponsors.')).toBeTruthy();
    expect((await screen.findAllByText('Example Co')).length).toBeGreaterThan(0);
  });

  it('distinguishes an empty sponsor list from an empty search filter and right-aligns Patterns', async () => {
    mockGetSponsors.mockResolvedValue([]);
    renderPage();
    expect(await screen.findAllByText('No sponsors yet.')).toHaveLength(2);
    cleanup();
    mockGetSponsors.mockResolvedValue([local(1, 'Acme')]);
    renderPage('/?q=nomatch');
    expect(await screen.findAllByText('No sponsors match these filters.')).toHaveLength(2);
    const header = screen.getByRole('columnheader', { name: /Patterns/ });
    expect(header.className).toContain('text-right');
  });
});
