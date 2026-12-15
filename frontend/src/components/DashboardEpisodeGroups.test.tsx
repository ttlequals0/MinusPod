import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import DashboardEpisodeGroups, { clampEpisodesPerPodcast } from './DashboardEpisodeGroups';
import type { Feed, EpisodeSummary } from '../api/types';

vi.mock('../api/feeds', () => ({
  reprocessEpisode: vi.fn(async () => ({ message: 'ok', mode: 'reprocess' as const })),
}));

function episodeSummary(overrides: Partial<EpisodeSummary> & { id: string }): EpisodeSummary {
  return {
    title: `Episode ${overrides.id}`,
    published: '2026-09-01T00:00:00Z',
    createdAt: '2026-09-01T00:00:00Z',
    status: 'completed',
    ...overrides,
  };
}

function renderGroups(feeds: Feed[], episodesPerPodcast = 3) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DashboardEpisodeGroups feeds={feeds} episodesPerPodcast={episodesPerPodcast} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('DashboardEpisodeGroups', () => {
  it('loads each row cover from the thumbnail address of its summary', () => {
    const thumb = '/api/v1/feeds/show-a/episodes/e1/artwork?size=thumb&v=0123456789ab';
    const feed: Feed = {
      slug: 'show-a', title: 'Show A', sourceUrl: 'https://example.com/a.xml', feedUrl: 'https://example.com/a.xml',
      episodeCount: 1,
      latestEpisodes: [episodeSummary({ id: 'e1', artworkUrl: 'https://cdn.example/c.jpg', artworkThumbUrl: thumb })],
    };
    const { container } = renderGroups([feed]);
    expect(Array.from(container.querySelectorAll('img')).map((img) => img.getAttribute('src'))).toContain(thumb);
  });

  it('renders one group per podcast with at most N episode rows', () => {
    const feed: Feed = {
      slug: 'show-a', title: 'Show A', sourceUrl: 'https://example.com/a.xml', feedUrl: 'https://example.com/a.xml',
      episodeCount: 4,
      latestEpisodes: [
        episodeSummary({ id: 'e1' }), episodeSummary({ id: 'e2' }),
        episodeSummary({ id: 'e3' }), episodeSummary({ id: 'e4' }),
      ],
    };
    renderGroups([feed], 3);
    expect(screen.getByRole('heading', { name: 'Show A' })).toBeTruthy();
    expect(screen.getByText('Episode e1')).toBeTruthy();
    expect(screen.getByText('Episode e2')).toBeTruthy();
    expect(screen.getByText('Episode e3')).toBeTruthy();
    expect(screen.queryByText('Episode e4')).toBeNull();
  });

  it('excludes a Recents feed rather than rendering it as an empty group', () => {
    const recents: Feed = {
      slug: 'recents', title: 'Recents', feedType: 'recents',
      sourceUrl: '', feedUrl: 'https://example.com/recents.xml', episodeCount: 10, latestEpisodes: [],
    };
    renderGroups([recents]);
    expect(screen.queryByRole('heading', { name: 'Recents' })).toBeNull();
    expect(screen.getByText('No feeds to show episodes for yet.')).toBeTruthy();
  });

  it('renders a feed with fewer than N episodes cleanly', () => {
    const feed: Feed = {
      slug: 'show-b', title: 'Show B', sourceUrl: 'https://example.com/b.xml', feedUrl: 'https://example.com/b.xml',
      episodeCount: 1, latestEpisodes: [episodeSummary({ id: 'e1' })],
    };
    renderGroups([feed], 3);
    expect(screen.getByText('Episode e1')).toBeTruthy();
  });

  it('renders a feed with no episodes without breaking the group', () => {
    const feed: Feed = {
      slug: 'show-c', title: 'Show C', sourceUrl: 'https://example.com/c.xml', feedUrl: 'https://example.com/c.xml',
      episodeCount: 0, latestEpisodes: [],
    };
    renderGroups([feed]);
    expect(screen.getByRole('heading', { name: 'Show C' })).toBeTruthy();
    expect(screen.getByText('No episodes yet.')).toBeTruthy();
  });

  it('group header links to the podcast and labels its section', () => {
    const feed: Feed = {
      slug: 'show-d', title: 'Show D', sourceUrl: 'https://example.com/d.xml', feedUrl: 'https://example.com/d.xml',
      episodeCount: 0, latestEpisodes: [],
    };
    renderGroups([feed]);
    const heading = screen.getByRole('heading', { name: 'Show D' });
    expect(heading.querySelector('a')?.getAttribute('href')).toBe('/feeds/show-d');
    expect(screen.getByRole('link', { name: 'View all episodes of Show D' }).getAttribute('href')).toBe('/feeds/show-d');
    expect(heading.id).toBeTruthy();
    expect(heading.closest('section')?.getAttribute('aria-labelledby')).toBe(heading.id);
  });

  it('shrinks the view-all link to an icon below sm so the title keeps its width', () => {
    const feed: Feed = {
      slug: 'show-f', title: 'Show F', sourceUrl: 'https://example.com/f.xml', feedUrl: 'https://example.com/f.xml',
      episodeCount: 0, latestEpisodes: [],
    };
    renderGroups([feed]);
    const link = screen.getByRole('link', { name: 'View all episodes of Show F' });
    expect(link.querySelector('svg')?.getAttribute('class')).toContain('sm:hidden');
    expect(link.querySelector('span')?.getAttribute('class')).toContain('hidden sm:inline');
  });

  it('disables a queued Actions menu while a sibling row stays actionable', async () => {
    const user = userEvent.setup();
    const feed: Feed = {
      slug: 'show-e', title: 'Show E', sourceUrl: 'https://example.com/e.xml', feedUrl: 'https://example.com/e.xml',
      episodeCount: 2,
      latestEpisodes: [
        episodeSummary({ id: 'e1', jobState: 'queued', status: 'processing' }),
        episodeSummary({ id: 'e2', jobState: 'idle' }),
      ],
    };
    renderGroups([feed]);
    const queuedRow = screen.getByText('Episode e1').closest('div.relative') as HTMLElement;
    const queuedButton = within(queuedRow).getByRole('button', { name: 'Actions' }) as HTMLButtonElement;
    expect(queuedButton.disabled).toBe(true);
    const idleRow = screen.getByText('Episode e2').closest('div.relative') as HTMLElement;
    const idleButton = within(idleRow).getByRole('button', { name: 'Actions' }) as HTMLButtonElement;
    expect(idleButton.disabled).toBe(false);
    await user.click(idleButton);
    expect(screen.getByRole('menuitem', { name: /Reprocess/ })).toBeTruthy();
    await user.keyboard('{Escape}');
  });

  it('collapses a podcast section, hiding its episodes, and persists the choice', async () => {
    const userEvent = (await import('@testing-library/user-event')).default;
    const user = userEvent.setup();
    localStorage.clear();
    const feed: Feed = {
      slug: 'show-a', title: 'Show A', sourceUrl: 'https://example.com/a.xml',
      feedUrl: 'https://example.com/a.xml', episodeCount: 1,
      latestEpisodes: [episodeSummary({ id: 'e1' })],
    };
    const { unmount } = renderGroups([feed], 3);
    expect(screen.queryByText('Episode e1')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Collapse Show A' }));
    // Collapsing unmounts the body (so it stops fetching episode images).
    expect(screen.queryByText('Episode e1')).toBeNull();
    // The header (and its links) stay visible while collapsed.
    expect(screen.getByRole('heading', { name: 'Show A' })).toBeTruthy();
    unmount();
    renderGroups([feed], 3);
    expect(screen.queryByText('Episode e1')).toBeNull();
    expect(screen.getByRole('button', { name: 'Expand Show A' })).toBeTruthy();
  });

  it('shows a "queued" status badge for a row whose jobState is queued', () => {
    const feed: Feed = {
      slug: 'show-f', title: 'Show F', sourceUrl: 'https://example.com/f.xml', feedUrl: 'https://example.com/f.xml',
      episodeCount: 1,
      latestEpisodes: [episodeSummary({ id: 'e1', jobState: 'queued', status: 'pending' })],
    };
    renderGroups([feed]);
    expect(screen.getByText('Queued')).toBeTruthy();
  });

  it('collapses and expands all feed groups via bulk controls and surfaces header badges when collapsed', async () => {
    const user = userEvent.setup();
    localStorage.clear();
    const feedA: Feed = {
      slug: 'show-a', title: 'Show A', sourceUrl: 'https://example.com/a.xml', feedUrl: 'https://example.com/a.xml',
      episodeCount: 2,
      latestEpisodes: [
        episodeSummary({ id: 'a1', status: 'completed', pendingReviewCount: 2 }),
        episodeSummary({ id: 'a2', status: 'failed' }),
      ],
    };
    const feedB: Feed = {
      slug: 'show-b', title: 'Show B', sourceUrl: 'https://example.com/b.xml', feedUrl: 'https://example.com/b.xml',
      episodeCount: 1,
      latestEpisodes: [episodeSummary({ id: 'b1', status: 'processing', jobState: 'processing' })],
    };
    renderGroups([feedA, feedB]);
    expect(screen.getByText('Episode a1')).toBeTruthy();
    expect(screen.getByText('Episode b1')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Collapse all' }));
    expect(screen.queryByText('Episode a1')).toBeNull();
    expect(screen.queryByText('Episode b1')).toBeNull();
    expect(screen.getByText('2 held')).toBeTruthy();
    expect(screen.getByText('1 failed')).toBeTruthy();
    expect(screen.getByText('1 active')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Expand all' }));
    expect(screen.getByText('Episode a1')).toBeTruthy();
    expect(screen.getByText('Episode b1')).toBeTruthy();
  });
});

describe('clampEpisodesPerPodcast', () => {
  it('clamps to the 1-10 bounded range and falls back on non-finite input', () => {
    expect(clampEpisodesPerPodcast(0)).toBe(1);
    expect(clampEpisodesPerPodcast(25)).toBe(10);
    expect(clampEpisodesPerPodcast(3)).toBe(3);
    expect(clampEpisodesPerPodcast(NaN)).toBe(3);
  });
});

describe('DashboardEpisodeGroups: projection fields', () => {
  const feed: Feed = {
    slug: 'show-c', title: 'Show C', sourceUrl: 'https://example.com/c.xml',
    feedUrl: 'https://example.com/c.xml', episodeCount: 2,
    latestEpisodes: [
      episodeSummary({
        id: 'held', status: 'completed', pendingReviewCount: 2,
        passthroughEnabled: true, processedAt: '2026-09-02T00:00:00Z', hasBeenProcessed: true,
      }),
      episodeSummary({
        id: 'broken', status: 'failed', error: 'Transcription timed out',
        hasBeenProcessed: false,
      }),
    ],
  };

  it('keeps the hold, pass-through and failure signals on the card', () => {
    renderGroups([feed]);
    expect(screen.getByText('2 held')).toBeTruthy();
    expect(screen.getByText('Pass-through')).toBeTruthy();
    expect(screen.getByTitle('Transcription timed out')).toBeTruthy();
  });

  it('shows the Pass-through chip on a dashboard row from processedMode', () => {
    renderGroups([{
      ...feed,
      latestEpisodes: [episodeSummary({
        id: 'relay', status: 'completed', processedMode: 'passthrough', hasBeenProcessed: true,
      })],
    }]);
    expect(screen.getByText('Pass-through')).toBeTruthy();
  });

  it('shows the Audio removed chip on a dashboard row from the summary field', () => {
    const purged = { ...feed, latestEpisodes: [
      episodeSummary({ id: 'purged', status: 'discovered', hasBeenProcessed: true, audioRemoved: true }),
      episodeSummary({ id: 'fresh', status: 'discovered', audioRemoved: false }),
    ] };
    renderGroups([purged]);
    expect(screen.getAllByText('Audio removed')).toHaveLength(1);
  });

  it('hides the Audio removed chip on a dashboard row that is queued again', () => {
    const queued = { ...feed, latestEpisodes: [
      episodeSummary({ id: 'again', status: 'discovered', hasBeenProcessed: true, audioRemoved: true, jobState: 'queued' }),
    ] };
    renderGroups([queued]);
    expect(screen.queryByText('Audio removed')).toBeNull();
  });

  it('offers Process or Reprocess from hasBeenProcessed', async () => {
    const user = userEvent.setup();
    renderGroups([feed]);
    const processedRow = screen.getByText('Episode held').closest('div.relative') as HTMLElement;
    await user.click(within(processedRow).getByRole('button', { name: 'Actions' }));
    expect(screen.getByRole('menuitem', { name: /Reprocess/ })).toBeTruthy();
    await user.keyboard('{Escape}');
    const unprocessedRow = screen.getByText('Episode broken').closest('div.relative') as HTMLElement;
    await user.click(within(unprocessedRow).getByRole('button', { name: 'Actions' }));
    expect(screen.getByRole('menuitem', { name: /^Process/ })).toBeTruthy();
    await user.keyboard('{Escape}');
  });

  it('gives the artwork link an accessible name', () => {
    renderGroups([feed]);
    expect(screen.getByRole('link', { name: 'Show C cover art' })).toBeTruthy();
  });
});
