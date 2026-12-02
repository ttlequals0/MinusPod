import { fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { ScopeBadge } from './ScopeBadge';
import { CommunityBadge } from './CommunityBadge';

vi.mock('../api/feeds', () => ({
  getPlatforms: () => Promise.resolve([{ id: 'example_dai', name: 'Example DAI' }]),
}));

const network = { scope: 'network' as const, network_id: 'example-network-with-a-long-name', podcast_name: null };

describe('ScopeBadge', () => {
  it('truncates the text in an inner span and keeps the full text in the title', () => {
    render(<ScopeBadge pattern={network} truncate />);
    const badge = screen.getByTitle('Network: example-network-with-a-long-name');
    expect(badge.className).toContain('max-w-full');
    expect(badge.firstElementChild?.className).toContain('truncate');
  });

  it('wraps instead of truncating when truncation is not requested', () => {
    render(<ScopeBadge pattern={network} />);
    const badge = screen.getByTitle('Network: example-network-with-a-long-name');
    expect(badge.className).toContain('whitespace-normal!');
    expect(badge.querySelector('.truncate')).toBeNull();
  });

  it('titles the global and podcast variants', () => {
    render(<><ScopeBadge pattern={{ scope: 'global', network_id: null, podcast_name: null }} truncate /><ScopeBadge pattern={{ scope: 'podcast', network_id: null, podcast_name: 'Example Podcast' }} truncate /></>);
    expect(screen.getByTitle('Global')).toBeDefined();
    expect(screen.getByTitle('Example Podcast')).toBeDefined();
  });
});

describe('ScopeBadge platform scope', () => {
  const wrap = (node: React.ReactNode) => (
    <QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>
  );

  it('shows the platform display name once the list loads', async () => {
    render(wrap(<ScopeBadge pattern={{ scope: 'platform', network_id: null, podcast_name: null, dai_platform: 'example_dai' }} truncate />));
    expect(await screen.findByTitle('Platform: Example DAI')).toBeDefined();
  });

  it('falls back to the id for a platform that is not on the list', async () => {
    render(wrap(<ScopeBadge pattern={{ scope: 'platform', network_id: null, podcast_name: null, dai_platform: 'retired_dai' }} />));
    expect(await screen.findByTitle('Platform: retired_dai')).toBeDefined();
  });
});

describe('CommunityBadge', () => {
  it('shows a short label, with the id and protection in the title and on click', () => {
    render(<CommunityBadge communityId="abc-123" version={3} protected />);
    const button = screen.getByTitle('AdSieve v3 - abc-123 - protected');
    expect(button.textContent).toBe('AdSieve v3');
    fireEvent.click(button);
    expect(button.textContent).toBe('AdSieve v3 - abc-123 - protected');
  });
});
