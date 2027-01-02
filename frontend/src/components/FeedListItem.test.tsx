// Cover art links to the feed (#718) without adding a second focus stop or
// a second accessible name, matching FeedCard's grid equivalent.
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import FeedListItem from './FeedListItem';
import type { Feed } from '../api/types';

function makeFeed(overrides: Partial<Feed> = {}): Feed {
  return {
    slug: 'example-podcast',
    title: 'Example Podcast',
    sourceUrl: 'https://example.com/feed.xml',
    feedUrl: 'https://example.com/feed.xml',
    episodeCount: 3,
    ...overrides,
  };
}

function renderItem(feed: Feed) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <FeedListItem feed={feed} onRefresh={vi.fn()} onDelete={vi.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('FeedListItem artwork link', () => {
  it('wraps the artwork in a link to the feed that is hidden from keyboard and a11y tree', () => {
    renderItem(makeFeed());
    const links = screen.getAllByRole('link', { hidden: true }).filter(
      (el) => el.getAttribute('href') === '/feeds/example-podcast',
    );
    const artworkLink = links.find((el) => el.getAttribute('aria-hidden') === 'true');
    expect(artworkLink).toBeDefined();
    expect(artworkLink?.getAttribute('tabindex')).toBe('-1');
  });

  it('keeps exactly one accessible link to the feed destination', () => {
    renderItem(makeFeed());
    const links = screen.getAllByRole('link', { name: 'Example Podcast' });
    expect(links).toHaveLength(1);
  });

  it('stacks actions below the title row on narrow viewports and hides Refresh for one-offs', () => {
    const { container, rerender } = renderItem(makeFeed({
      remoteFeedUrl: 'https://relay.example.com/t/example-podcast/feed.xml?key=abc',
    }));
    expect((container.firstChild as HTMLElement).className).toContain('flex-wrap');
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeTruthy();

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <FeedListItem
            feed={makeFeed({ feedType: 'youtube', youtubeSourceKind: 'oneoff' })}
            onRefresh={vi.fn()}
            onDelete={vi.fn()}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.queryByRole('button', { name: 'Refresh' })).toBeNull();
  });
});

describe('FeedListItem followers', () => {
  it.each([[0, 'No followers'], [1, '1 follower'], [4, '4 followers']])('shows %s as %s', (count, text) => {
    renderItem(makeFeed({ followerCount: count }));
    expect(screen.getByText(text)).toBeTruthy();
  });

  it('shows nothing when the count is absent', () => {
    renderItem(makeFeed());
    expect(screen.queryByText(/follower/)).toBeNull();
  });
});
