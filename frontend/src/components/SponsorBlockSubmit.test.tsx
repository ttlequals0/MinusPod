import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import SponsorBlockSubmit from './SponsorBlockSubmit';
import { iconSizes } from './rowActionStyles';

const mockGetCandidates = vi.fn();
const mockSubmitSponsorBlock = vi.fn();

vi.mock('../api/feeds', () => ({
  episodeOriginalUrl: (slug: string, id: string) => `/api/v1/feeds/${slug}/episodes/${id}/original.mp3`,
  getSponsorBlockCandidates: (...args: unknown[]) => mockGetCandidates(...args),
  submitSponsorBlock: (...args: unknown[]) => mockSubmitSponsorBlock(...args),
}));

const seg = (start: number, end: number) => ({
  start, end, category: 'sponsor', sbCategory: 'sponsor', evidence: [], submission: null,
});

async function openDialog() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <SponsorBlockSubmit slug="example-podcast" episodeId="a1b2c3d4e5f6" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Submit to SponsorBlock' }));
  await screen.findByRole('dialog');
}

describe('SponsorBlockSubmit', () => {
  let play: MockInstance<() => Promise<void>>;
  let pause: MockInstance<() => void>;

  beforeEach(() => {
    play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    pause = vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    mockGetCandidates.mockReset().mockResolvedValue({
      allowed: true, reason: null, segments: [seg(10, 40), seg(125, 150)],
    });
  });

  afterEach(() => vi.restoreAllMocks());

  it('explains service_down', async () => {
    mockGetCandidates.mockResolvedValue({ allowed: false, reason: 'service_down', segments: [] });
    await openDialog();
    expect(await screen.findByText('SponsorBlock is unreachable right now. Try again later.')).toBeTruthy();
  });

  it('gives each candidate a play button that names the span', async () => {
    await openDialog();
    expect(await screen.findByRole('button', { name: 'Play segment 0:10 to 0:40' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Play segment 2:05 to 2:30' })).toBeTruthy();
  });

  it('sizes each play button like the 44 px label row beside it', async () => {
    await openDialog();
    const play = await screen.findByRole('button', { name: 'Play segment 0:10 to 0:40' });
    for (const token of iconSizes.full.target.split(' ')) expect(play.className).toContain(token);
    expect(play.nextElementSibling?.className).toContain('min-h-11');
  });

  it('does not toggle the checkbox when play is clicked', async () => {
    await openDialog();
    const list = await screen.findByRole('list');
    const box = within(list).getAllByRole('checkbox')[0] as HTMLInputElement;
    fireEvent.click(screen.getByRole('button', { name: 'Play segment 0:10 to 0:40' }));
    expect(box.checked).toBe(false);
    expect(play).toHaveBeenCalledTimes(1);
  });

  it('stops the first segment when a second one starts', async () => {
    await openDialog();
    fireEvent.click(await screen.findByRole('button', { name: 'Play segment 0:10 to 0:40' }));
    await screen.findByRole('button', { name: 'Pause segment 0:10 to 0:40' });
    fireEvent.click(screen.getByRole('button', { name: 'Play segment 2:05 to 2:30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Pause segment 2:05 to 2:30' })).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Play segment 0:10 to 0:40' })).toBeTruthy();
  });

  it('pauses audio when the dialog closes', async () => {
    await openDialog();
    fireEvent.click(await screen.findByRole('button', { name: 'Play segment 0:10 to 0:40' }));
    pause.mockClear();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(pause).toHaveBeenCalled();
  });

  it('keeps the dialog open and shows rejected outcome with detail', async () => {
    mockSubmitSponsorBlock.mockReset().mockResolvedValue({
      results: [{ start: 10, end: 40, category: 'sponsor', status: 'rejected', at: '2026-11-25T00:00:00Z', detail: 'Segment too short' }],
    });
    await openDialog();
    const list = await screen.findByRole('list');
    const box = within(list).getAllByRole('checkbox')[0] as HTMLInputElement;
    fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: 'Submit 1 segment' }));
    expect(await screen.findByText(/Rejected: Segment too short/)).toBeTruthy();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('keeps the dialog open and shows duplicate outcome', async () => {
    mockSubmitSponsorBlock.mockReset().mockResolvedValue({
      results: [{ start: 10, end: 40, category: 'sponsor', status: 'duplicate', at: '2026-11-25T00:00:00Z' }],
    });
    await openDialog();
    const list = await screen.findByRole('list');
    const box = within(list).getAllByRole('checkbox')[0] as HTMLInputElement;
    fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: 'Submit 1 segment' }));
    expect(await screen.findByText('Already on SponsorBlock')).toBeTruthy();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('keeps outcomes separate for candidates 0.3 s apart', async () => {
    mockGetCandidates.mockResolvedValue({
      allowed: true, reason: null, segments: [seg(10, 40), seg(10.3, 40.3)],
    });
    mockSubmitSponsorBlock.mockReset().mockResolvedValue({
      results: [
        { start: 10, end: 40, category: 'sponsor', status: 'rejected', at: '2026-11-25T00:00:00Z', detail: 'Too short' },
        { start: 10.3, end: 40.3, category: 'sponsor', status: 'duplicate', at: '2026-11-25T00:00:00Z' },
      ],
    });
    await openDialog();
    const list = await screen.findByRole('list');
    for (const box of within(list).getAllByRole('checkbox')) fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: 'Submit 2 segments' }));
    expect(await screen.findByText('Rejected: Too short')).toBeTruthy();
    expect(screen.getAllByText('Already on SponsorBlock')).toHaveLength(1);
    expect(screen.getAllByText(/Rejected/)).toHaveLength(1);
  });

  it('toggles all eligible segments via Select all / Deselect all', async () => {
    await openDialog();
    const selectAll = await screen.findByRole('checkbox', { name: 'Select all' }) as HTMLInputElement;
    expect(screen.getByText('0 of 2 selected')).toBeTruthy();
    fireEvent.click(selectAll);
    expect(screen.getByText('2 of 2 selected')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Submit 2 segments' })).toBeTruthy();
    const deselectAll = screen.getByRole('checkbox', { name: 'Deselect all' }) as HTMLInputElement;
    expect(deselectAll.checked).toBe(true);
    fireEvent.click(deselectAll);
    expect(screen.getByText('0 of 2 selected')).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Submit 0 segments' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('renders a disabled button with the block reason when not allowed', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <SponsorBlockSubmit
            slug="example-podcast"
            episodeId="a1b2c3d4e5f6"
            submitAllowed={false}
            blockReason="community_marks"
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const btn = screen.getByRole('button', { name: 'Submit to SponsorBlock' }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toContain('already has community SponsorBlock marks');
    expect(screen.getByText(/already has community SponsorBlock marks/)).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Open YouTube settings' })).toBeNull();
  });

  it.each(['disabled', 'no_user_id'] as const)('links to YouTube settings when blocked with %s', (reason) => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <SponsorBlockSubmit
            slug="example-podcast"
            episodeId="a1b2c3d4e5f6"
            submitAllowed={false}
            blockReason={reason}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const link = screen.getByRole('link', { name: 'Open YouTube settings' });
    expect(link.getAttribute('href')).toBe('/settings#youtube');
  });
});
