import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import EpisodeList from './EpisodeList';
import type { Episode } from '../api/types';
import { tint } from './badgeStyles';

describe('EpisodeList', () => {
  it('loads a row cover from the thumbnail address the API gave', () => {
    const thumb = '/api/v1/feeds/show/episodes/ep7/artwork?size=thumb&v=0123456789ab';
    const episode = {
      id: 'ep7', title: 'With cover', published: '2026-09-10T00:00:00Z', status: 'completed',
      artworkUrl: 'https://cdn.example/c.jpg', artworkThumbUrl: thumb,
    } as Episode;
    const { container } = render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(container.querySelector('img')!.getAttribute('src')).toBe(thumb);
  });

  it('falls back to the feed cover for a row without a thumbnail address', () => {
    const episode = { id: 'ep8', title: 'No cover', published: '2026-09-10T00:00:00Z', status: 'completed', artworkThumbUrl: null } as Episode;
    const { container } = render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(container.querySelector('img')!.getAttribute('src')).toBe('/api/v1/feeds/show/artwork');
  });

  it('links a recents row to its source feed and names it', () => {
    const episode = {
      id: 'ep1', title: 'From alpha', published: '2026-09-10T00:00:00Z', status: 'completed',
      feedSlug: 'alpha', feedTitle: 'Alpha Show',
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="recents" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByRole('link', { name: /From alpha/ }).getAttribute('href')).toBe('/feeds/alpha/episodes/ep1');
    expect(screen.getByText('Alpha Show')).toBeTruthy();
  });

  it('links an ordinary row within its own feed', () => {
    const episode = { id: 'ep2', title: 'Own', published: '2026-09-10T00:00:00Z', status: 'completed' } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByRole('link', { name: /Own/ }).getAttribute('href')).toBe('/feeds/show/episodes/ep2');
  });

  it('does not offer a select checkbox for a row with jobState queued', () => {
    const episode = {
      id: 'ep3', title: 'Queued one', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'queued',
    } as Episode;
    render(
      <MemoryRouter>
        <EpisodeList feedSlug="show" episodes={[episode]} selectedIds={new Set()} onToggle={() => {}} />
      </MemoryRouter>
    );
    expect(screen.queryByRole('checkbox', { name: 'Select Queued one' })).toBeNull();
  });

  it('leaves a sibling idle row selectable while another row is queued', () => {
    const queued = {
      id: 'ep4', title: 'Queued', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'queued',
    } as Episode;
    const idle = {
      id: 'ep5', title: 'Idle', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'idle',
    } as Episode;
    render(
      <MemoryRouter>
        <EpisodeList feedSlug="show" episodes={[queued, idle]} selectedIds={new Set()} onToggle={() => {}} />
      </MemoryRouter>
    );
    expect(screen.getAllByRole('checkbox', { name: /^Select / })).toHaveLength(1);
  });

  it('offers a select checkbox for a row with jobState idle', () => {
    const episode = {
      id: 'ep6', title: 'Idle one', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'idle',
    } as Episode;
    render(
      <MemoryRouter>
        <EpisodeList feedSlug="show" episodes={[episode]} selectedIds={new Set()} onToggle={() => {}} />
      </MemoryRouter>
    );
    expect(screen.getByRole('checkbox', { name: 'Select Idle one' })).toBeTruthy();
  });

  it('renders the checkbox directly without a nested button wrapper and preserves shiftKey', async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    const episode = {
      id: 'ep9', title: 'Tap me', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'idle',
    } as Episode;
    render(
      <MemoryRouter>
        <EpisodeList feedSlug="show" episodes={[episode]} selectedIds={new Set()} onToggle={onToggle} />
      </MemoryRouter>
    );
    const input = screen.getByRole('checkbox', { name: 'Select Tap me' });
    expect(input.closest('button')).toBeNull();
    expect(input.parentElement?.className).not.toContain('pointer-events-none');
    await user.click(input);
    expect(onToggle).toHaveBeenCalledWith('ep9', false);
    await user.keyboard('{Shift>}');
    await user.click(input);
    await user.keyboard('{/Shift}');
    expect(onToggle).toHaveBeenLastCalledWith('ep9', true);
  });

  it('shows a Pass-through chip when passthroughEnabled is true', () => {
    const episode = {
      id: 'ep7', title: 'Relayed', published: '2026-09-10T00:00:00Z', status: 'completed', passthroughEnabled: true,
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText('Pass-through')).toBeTruthy();
  });

  it('shows a Pass-through chip when the episode was processed in pass-through', () => {
    const episode = {
      id: 'ep9', title: 'Feed relay', published: '2026-09-10T00:00:00Z', status: 'completed', processedMode: 'passthrough',
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText('Pass-through')).toBeTruthy();
  });

  it('omits the Pass-through chip for other processed modes', () => {
    const episode = {
      id: 'ep10', title: 'Cut', published: '2026-09-10T00:00:00Z', status: 'completed', processedMode: 'standard',
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText('Pass-through')).toBeNull();
  });

  it('omits the Pass-through chip when passthroughEnabled is falsy', () => {
    const episode = {
      id: 'ep8', title: 'Normal', published: '2026-09-10T00:00:00Z', status: 'completed',
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText('Pass-through')).toBeNull();
  });

  it('shows an Audio removed chip only when audioRemoved is true', () => {
    const base = { published: '2026-09-10T00:00:00Z', status: 'discovered' };
    const episodes = [
      { ...base, id: 'ep20', title: 'Purged', hasBeenProcessed: true, audioRemoved: true },
      { ...base, id: 'ep21', title: 'Fresh', audioRemoved: false },
      { ...base, id: 'ep22', title: 'Older response' },
    ] as Episode[];
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={episodes} /></MemoryRouter>);
    const chips = screen.getAllByText('Audio removed');
    expect(chips).toHaveLength(1);
    const badge = chips[0].parentElement as HTMLElement;
    expect(badge.previousElementSibling?.textContent).toBe('Discovered');
    expect(badge.className).toContain(tint.pink);
  });

  it.each([
    ['queued', 0], ['processing', 0], ['submitting', 0], ['idle', 1], [undefined, 1],
  ])('with jobState %s shows %i Audio removed chip(s)', (jobState, count) => {
    const episode = {
      id: 'ep23', title: 'Purged', published: '2026-09-10T00:00:00Z', status: 'discovered',
      audioRemoved: true, jobState,
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryAllByText('Audio removed')).toHaveLength(count);
  });

  it('shows a Filtered chip naming the matched filter', () => {
    const episode = {
      id: 'ep9', title: 'Skipped', published: '2026-09-10T00:00:00Z', status: 'discovered', titleSkipped: true,
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText('Filtered').getAttribute('title')).toBe(
      "Matches this feed's title filter, so automatic processing skips it"
    );
  });

  it('names every matched filter in the Filtered chip tooltip', () => {
    const episode = {
      id: 'ep10', title: 'Skipped', published: '2026-09-10T00:00:00Z', status: 'discovered',
      titleSkipped: true, descriptionSkipped: true, durationSkipped: true,
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText('Filtered').getAttribute('title')).toContain('title, description and duration filter');
  });

  it('omits the Filtered chip when no filter matches', () => {
    const episode = {
      id: 'ep11', title: 'Normal', published: '2026-09-10T00:00:00Z', status: 'discovered',
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText('Filtered')).toBeNull();
  });

  it('shows the SponsorBlock state under the title', () => {
    const episode = {
      id: 'ep8', title: 'Video', published: '2026-09-10T00:00:00Z', status: 'discovered',
      sponsorBlock: { state: 'probing', attempts: 2, nextCheckAt: new Date(Date.now() + 25 * 60000 + 30000).toISOString(), segmentCount: 0, note: null, lastError: null },
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="yt" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText(/Waiting for SponsorBlock, attempt 2, next check in 2\d min/)).toBeTruthy();
  });

  it('shows no SponsorBlock text when the episode has none', () => {
    const episode = { id: 'ep9', title: 'Plain', published: '2026-09-10T00:00:00Z', status: 'completed', sponsorBlock: null } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText(/SponsorBlock/)).toBeNull();
  });

  it('shows an awaiting approval chip beside the held chip', () => {
    const episode = {
      id: 'ep10', title: 'Waiting', published: '2026-09-10T00:00:00Z', status: 'completed',
      awaitingApproval: true, pendingReviewCount: 2,
    } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.getByText('awaiting approval')).toBeTruthy();
    expect(screen.getByText('2 held')).toBeTruthy();
  });

  it('omits the awaiting approval chip for an approved episode', () => {
    const episode = { id: 'ep11', title: 'Done', published: '2026-09-10T00:00:00Z', status: 'completed', awaitingApproval: false } as Episode;
    render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText('awaiting approval')).toBeNull();
  });

  it('shows mobile artwork thumbnail and places dot-separated metadata and status badge on one row', () => {
    const episode = {
      id: 'ep12', title: 'Compact row', published: '2026-09-10T00:00:00Z', status: 'completed',
      duration: 3180, ad_count: 3,
    } as Episode;
    const { container } = render(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    const img = container.querySelector('img')!;
    expect(img.className).toContain('w-11');
    expect(img.className).not.toContain('hidden');
    const durationEl = screen.getByText('53m');
    const adsEl = screen.getByText('3 ads detected');
    const statusEl = screen.getByText('Completed');
    expect(durationEl.parentElement).toBe(statusEl.parentElement);
    expect(adsEl.parentElement).toBe(statusEl.parentElement);
  });

  it('names the channel on a one-offs row only', () => {
    const episode = {
      id: 'ep9', title: 'Clip', published: '2026-09-10T00:00:00Z', status: 'completed', author: 'Example Channel',
    } as Episode;
    const { rerender } = render(<MemoryRouter><EpisodeList feedSlug="one-offs" episodes={[episode]} showAuthor /></MemoryRouter>);
    expect(screen.getByText('Example Channel')).toBeTruthy();
    rerender(<MemoryRouter><EpisodeList feedSlug="show" episodes={[episode]} /></MemoryRouter>);
    expect(screen.queryByText('Example Channel')).toBeNull();
  });
});
