/**
 * Queue-hold row in the global status bar. A paused or waiting queue counts as activity, or the bar would
 * hide the one state worth explaining.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act, cleanup } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import GlobalStatusBar from './GlobalStatusBar';
import { makeFailoverTarget } from '../test/failover';
import { getUiPrefs, markUiPrefsHydrated, reloadUiPrefsFromStorage } from '../utils/uiPrefs';

vi.mock('../api/preferences', () => ({ putUiPreferences: () => Promise.resolve({ preferences: {} }) }));
const retryCommunityHold = vi.hoisted(() => vi.fn());
vi.mock('../api/community', async (importActual) => ({
  ...(await importActual<typeof import('../api/community')>()),
  retryCommunityHold,
}));

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  resolve: (response: Response) => void;

  constructor(resolve: (response: Response) => void) {
    this.resolve = resolve;
    FakeEventSource.instances.push(this);
  }

  async emit(payload: unknown) {
    await act(async () => {
      this.resolve(new Response(JSON.stringify(payload), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    });
  }
}

function makeStatus(overrides = {}) {
  return {
    currentJob: null,
    queueLength: 0,
    queuedEpisodes: [],
    feedRefreshes: [],
    lastUpdated: Date.now() / 1000,
    ...overrides,
  };
}

function emptyHold(overrides = {}) {
  return {
    queuePaused: false,
    holdUntil: null,
    holdSince: null,
    offlineHeld: 0,
    offlineServices: [],
    ...overrides,
  };
}

/** The hold detail is one list item; the collapsed summary repeats the same
 *  words, so match on the row rather than on the text. */
function holdRow(match: string) {
  const row = screen.getAllByRole('listitem')
    .find((li) => li.textContent?.includes(match));
  expect(row).toBeDefined();
  return row as HTMLElement;
}

/** The chip's noun is a span hidden on phones, so match the whole chip. */
function chip(text: string) {
  return screen.getByText((_, el) => el?.tagName === 'SPAN' && el.textContent === text);
}

async function renderBar(status: unknown) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const utils = render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <GlobalStatusBar />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  await FakeEventSource.instances[0].emit(status);
  return utils;
}

function installStatusFetch() {
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => {
    new FakeEventSource(resolve);
  })));
}

describe('GlobalStatusBar queue holds', () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    installStatusFetch();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('stays hidden when the queue is idle and nothing is held', async () => {
    const { container } = await renderBar(makeStatus({ hold: emptyHold() }));
    expect(container.firstChild).toBeNull();
  });

  it('appears on an otherwise idle queue when a rate-limit pause is active', async () => {
    const holdUntil = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      hold: emptyHold({ queuePaused: true, holdUntil }),
    }));
    // The chip says when the pause lifts, not that it started.
    expect(screen.getByText(/^Paused until \d{1,2}:\d{2}/)).toBeDefined();
  });

  it('hides once the pause has lifted', async () => {
    const { container } = await renderBar(makeStatus({ hold: emptyHold() }));
    expect(container.firstChild).toBeNull();
  });

  it('says when an active hold started alongside its reset time', async () => {
    const holdSince = new Date(Date.now() - 20 * 60 * 1000).toISOString();
    const holdUntil = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      hold: emptyHold({ queuePaused: true, holdSince, holdUntil }),
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('Provider rate limit');
    // The reset time leads; when the pause began follows it.
    expect(detail.textContent).toMatch(/^Provider rate limit\. Resumes \d{1,2}:\d{2}/);
    expect(detail.textContent).toMatch(/Paused since \d{1,2}:\d{2}/);
  });

  it('names the unreachable service rather than only counting held episodes', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 2,
        offlineServices: [{
          service: 'whisper', held: 2, reachable: false,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    expect(screen.getByText('Whisper endpoint unreachable')).toBeDefined();
  });

  it('names SponsorBlock without implying the queue is paused', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 2,
        offlineServices: [{
          service: 'sponsorblock', held: 2, reachable: false,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    expect(screen.getByText('SponsorBlock unreachable')).toBeDefined();
    expect(screen.queryByText('Queue paused')).toBeNull();
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('SponsorBlock');
    expect(detail.textContent).toMatch(/^SponsorBlock unreachable, last tried \d{1,2}:\d{2}/);
    expect(detail.textContent).toContain('2 episodes waiting');
    expect(detail.textContent).toContain('Others keep processing.');
  });

  it('surfaces a SponsorBlock-only outage that offlineHeld does not count', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 0,
        queuePaused: false,
        offlineServices: [{
          service: 'sponsorblock', held: 2, reachable: false,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    expect(screen.getByText('SponsorBlock unreachable')).toBeDefined();
    expect(screen.queryByText('Queue paused')).toBeNull();
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('SponsorBlock');
    expect(detail.textContent).toMatch(/^SponsorBlock unreachable, last tried \d{1,2}:\d{2}/);
    expect(detail.textContent).toContain('2 episodes waiting');
  });

  it('words a reachable SponsorBlock wait as waiting, not unreachable', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 0,
        queuePaused: false,
        offlineServices: [{
          service: 'sponsorblock', held: 3, reachable: true,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    expect(screen.getByText('3 episodes waiting on SponsorBlock')).toBeDefined();
    expect(screen.queryByText(/unreachable/)).toBeNull();
    expect(screen.queryByText('Queue paused')).toBeNull();
  });

  describe('SponsorBlock waiting episodes', () => {
    const future = () => new Date(Date.now() + 20 * 60 * 1000).toISOString();
    const ep = (n: number, extra = {}) => ({
      slug: 'example-podcast', episodeId: `a1b2c3d4e5f${n}`, title: `Episode ${n}`,
      state: 'waiting', nextCheckAt: future(), attempts: 0, ...extra,
    });
    const open = async (sb: Record<string, unknown>) => {
      await renderBar(makeStatus({
        hold: emptyHold({
          offlineServices: [{ service: 'sponsorblock', reachable: true, checkedAt: null, ...sb }],
        }),
      }));
      act(() => {
        screen.getByRole('button', { name: 'Expand status bar' }).click();
      });
    };

    it('describes one waiting episode with the shared SponsorBlock label', async () => {
      await open({ held: 1, waiting: [ep(1, { attempts: 2 })] });
      expect(holdRow('Episode 1').textContent)
        .toBe('"Episode 1": Waiting for SponsorBlock, attempt 2, next check in 20 min. Others keep processing.');
      expect(screen.queryByText(/last checked/)).toBeNull();
    });

    it('adds a tail line when more episodes are held than listed', async () => {
      await open({ held: 5, waiting: [ep(1), ep(2), ep(3)] });
      expect(holdRow('Episode 3').textContent).not.toContain('Others keep processing');
      expect(holdRow('And 2 more waiting on SponsorBlock.').textContent)
        .toBe('And 2 more waiting on SponsorBlock. Others keep processing.');
    });

    it('says queued when there is no next check time', async () => {
      await open({ held: 1, waiting: [ep(1, { nextCheckAt: null })] });
      expect(holdRow('Episode 1').textContent)
        .toBe('"Episode 1": Waiting for SponsorBlock, queued. Others keep processing.');
    });

    it('drops the quoted title when an episode has none', async () => {
      await open({ held: 1, waiting: [ep(1, { title: '', nextCheckAt: null })] });
      expect(holdRow('Waiting for SponsorBlock, queued.').textContent)
        .toBe('Waiting for SponsorBlock, queued. Others keep processing.');
    });

    it('counts held episodes when the list is empty, without the probe wording', async () => {
      await open({ held: 2, waiting: [], checkedAt: new Date().toISOString() });
      expect(holdRow('2 episodes waiting on SponsorBlock.').textContent)
        .toBe('2 episodes waiting on SponsorBlock. Others keep processing.');
      expect(screen.queryByText(/reachable at last check|last checked/)).toBeNull();
    });

    it('keeps service wording when SponsorBlock is unreachable', async () => {
      await open({ held: 1, reachable: false, checkedAt: new Date().toISOString(), waiting: [ep(1)] });
      const row = holdRow('SponsorBlock unreachable, last tried');
      expect(row.textContent).toMatch(/\. 1 episode waiting\. Others keep processing\.$/);
      expect(screen.queryByText(/Episode 1/)).toBeNull();
    });
  });

  it('shows the reset time once expanded', async () => {
    const holdUntil = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      hold: emptyHold({ queuePaused: true, holdUntil }),
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('Provider rate limit');
    expect(detail.textContent).toContain('in 29m');
    expect(detail.textContent).toContain('Queued episodes wait in place');
  });

  it('says an offline wait does not stop the rest of the queue', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 3,
        offlineServices: [{
          service: 'llm', held: 3, reachable: false,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('LLM provider');
    expect(detail.textContent).toContain('3 episodes waiting');
    expect(detail.textContent).toContain('Others keep processing.');
  });

  it('reports a service as unchecked before the first probe', async () => {
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 1,
        offlineServices: [{
          service: 'llm', held: 1, reachable: null, checkedAt: null,
        }],
      }),
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    expect(holdRow('not checked yet')).toBeDefined();
  });

  it('does not call a reachable service unchecked', async () => {
    // A service can hold episodes again between a recovery probe and the next
    // tick: reachable true with a real checkedAt must not read "not checked".
    await renderBar(makeStatus({
      hold: emptyHold({
        offlineHeld: 1,
        offlineServices: [{
          service: 'llm', held: 1, reachable: true,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    const detail = holdRow('LLM provider');
    expect(detail.textContent).toContain('reachable at last check');
    expect(detail.textContent).not.toContain('not checked yet');
  });

  it('tolerates a status frame with no hold block', async () => {
    const { container } = await renderBar(makeStatus());
    expect(container.firstChild).toBeNull();
  });

  it('shows a schedule hold when the window is closed with work queued', async () => {
    const nextChangeAt = new Date(Date.now() + 90 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      queueLength: 1,
      hold: emptyHold(),
      processingSchedule: { enabled: true, open: false, nextChangeAt },
    }));
    expect(screen.getByText(/^Outside schedule until \d{1,2}:\d{2}/)).toBeDefined();
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    expect(holdRow('Outside the processing schedule').textContent).toMatch(/Resumes .*\(in 1h/);
  });

  it('stays hidden when the window is closed and nothing is queued', async () => {
    const nextChangeAt = new Date(Date.now() + 90 * 60 * 1000).toISOString();
    const { container } = await renderBar(makeStatus({
      hold: emptyHold(),
      processingSchedule: { enabled: true, open: false, nextChangeAt },
    }));
    expect(container.firstChild).toBeNull();
  });

  it('stays hidden while the schedule is open or off', async () => {
    const open = await renderBar(makeStatus({
      hold: emptyHold(),
      processingSchedule: { enabled: true, open: true, nextChangeAt: null },
    }));
    expect(open.container.firstChild).toBeNull();
    open.unmount();
    FakeEventSource.instances = [];
    const off = await renderBar(makeStatus({
      processingSchedule: { enabled: false, open: true, nextChangeAt: null },
    }));
    expect(off.container.firstChild).toBeNull();
  });

  it('shows both the schedule hold and a rate-limit pause', async () => {
    const nextChangeAt = new Date(Date.now() + 90 * 60 * 1000).toISOString();
    const holdUntil = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      queueLength: 1,
      hold: emptyHold({ queuePaused: true, holdUntil }),
      processingSchedule: { enabled: true, open: false, nextChangeAt },
    }));
    expect(screen.getByText(/^Outside schedule until .+; Paused until/)).toBeDefined();
  });
});

function job(slug: string, id: string, title: string, stage = 'transcribing', progress = 20) {
  return { slug, episodeId: id, title, podcastName: slug, stage, progress,
    startedAt: Date.now() / 1000 - 60, elapsed: 60 };
}

describe('GlobalStatusBar multiple jobs', () => {
  beforeEach(() => { FakeEventSource.instances = []; installStatusFetch(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('shows the oldest job collapsed with a chip for the rest', async () => {
    const a = job('feed-a', '1', 'First'); const b = job('feed-b', '2', 'Second');
    await renderBar(makeStatus({ currentJob: a, jobs: [a, b], hold: emptyHold() }));
    expect(screen.getByText('First')).toBeDefined();
    expect(chip('+1 running')).toBeDefined();
  });

  it('renders the compact resume label beside the full one on a timed pause', async () => {
    const a = job('feed-a', '1', 'First'); const b = job('feed-b', '2', 'Second');
    const holdUntil = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await renderBar(makeStatus({
      currentJob: a, jobs: [a, b],
      hold: emptyHold({ queuePaused: true, holdUntil }),
    }));
    // Both hold labels are in the DOM; the breakpoint picks one.
    expect(screen.getByText(/^Paused until /)).toBeDefined();
    expect(screen.getByText(/^Resumes /)).toBeDefined();
    expect(chip('+1 running')).toBeDefined();
  });

  it('renders an offline hold label once beside a running job', async () => {
    const a = job('feed-a', '1', 'First');
    await renderBar(makeStatus({
      currentJob: a, jobs: [a],
      hold: emptyHold({
        offlineHeld: 2,
        offlineServices: [{
          service: 'whisper', held: 2, reachable: false,
          checkedAt: new Date().toISOString(),
        }],
      }),
    }));
    // No compact form for this label, so it must not be duplicated.
    expect(screen.getAllByText('Whisper endpoint unreachable')).toHaveLength(1);
  });

  it('lists every job with its own stage once expanded', async () => {
    const a = job('feed-a', '1', 'First', 'transcribing');
    const b = job('feed-b', '2', 'Second', 'detecting', 55);
    await renderBar(makeStatus({ currentJob: a, jobs: [a, b], hold: emptyHold() }));
    act(() => { screen.getByRole('button', { name: 'Expand status bar' }).click(); });
    const rows = screen.getAllByTestId('status-job');
    expect(rows).toHaveLength(2);
    expect(rows[1].textContent).toContain('Second');
    expect(rows[1].textContent).toContain('Detecting ads');
  });
});

describe('GlobalStatusBar failover', () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    installStatusFetch();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const target = (active: boolean) => makeFailoverTarget(
    active ? { active, source: 'manual', since: new Date().toISOString() } : {});

  it('shows on an idle queue while a target is failed over', async () => {
    await renderBar(makeStatus({
      hold: emptyHold(),
      failover: { active: ['llm-a'], targets: { 'llm-a': target(true), 'llm-b': target(false), transcriber: target(false) } },
    }));
    const bar = screen.getByRole('button', { name: 'Expand status bar' });
    expect(bar.textContent).toContain('Failover active: Provider A');
  });

  it('lists each failed-over target with its source once expanded', async () => {
    await renderBar(makeStatus({
      failover: { active: ['llm-a', 'transcriber'], targets: { 'llm-a': target(true), 'llm-b': target(false), transcriber: target(true) } },
    }));
    act(() => {
      screen.getByRole('button', { name: 'Expand status bar' }).click();
    });
    expect(holdRow('Provider A').textContent).toMatch(/via manual trigger/);
    expect(holdRow('Transcriber').textContent).toMatch(/since \d{1,2}:\d{2}/);
  });

  it('stays hidden when no target is failed over', async () => {
    const { container } = await renderBar(makeStatus({
      failover: { active: [], targets: { 'llm-a': target(false), 'llm-b': target(false), transcriber: target(false) } },
    }));
    expect(container.firstChild).toBeNull();
  });
});

describe('GlobalStatusBar completion invalidation', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    installStatusFetch();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('invalidates when one of several jobs finishes', async () => {
    const a = job('feed-a', '1', 'First');
    const b = job('feed-b', '2', 'Second');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    render(
      <QueryClientProvider client={client}>
        <GlobalStatusBar />
      </QueryClientProvider>,
    );
    const source = FakeEventSource.instances[0];
    await source.emit(makeStatus({ currentJob: a, jobs: [a, b], hold: emptyHold() }));
    invalidate.mockClear();
    // The newer job ends; currentJob still names the older one, so only the
    // key set says anything finished.
    await act(async () => { vi.advanceTimersByTime(2000); });
    await FakeEventSource.instances[1].emit(
      makeStatus({ currentJob: a, jobs: [a], hold: emptyHold() }));
    expect(invalidate.mock.calls.map((c) => c[0]?.queryKey)).toEqual([
      ['episode'], ['episodes'], ['feed'], ['feeds'], ['streaming-streams'],
    ]);
  });

  it('does not invalidate while the same jobs keep running', async () => {
    const a = job('feed-a', '1', 'First');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    render(
      <QueryClientProvider client={client}>
        <GlobalStatusBar />
      </QueryClientProvider>,
    );
    const source = FakeEventSource.instances[0];
    await source.emit(makeStatus({ currentJob: a, jobs: [a], hold: emptyHold() }));
    invalidate.mockClear();
    await act(async () => { vi.advanceTimersByTime(2000); });
    await FakeEventSource.instances[1].emit(
      makeStatus({ currentJob: a, jobs: [a], hold: emptyHold() }));
    expect(invalidate).not.toHaveBeenCalled();
  });
});

describe('GlobalStatusBar stage line', () => {
  beforeEach(() => { FakeEventSource.instances = []; installStatusFetch(); });
  afterEach(() => { vi.unstubAllGlobals(); });

  function withDetail(stageDetail: unknown) {
    const j = { ...job('feed-a', '1', 'First', 'pass1:transcribing'), stageDetail };
    return makeStatus({ currentJob: j, jobs: [j], hold: emptyHold() });
  }

  it('shows a stage line with its own aria values under the overall bar', async () => {
    await renderBar(withDetail({ processed: 894, total: 2706, unit: 'seconds' }));
    const bar = screen.getByRole('progressbar', { hidden: true });
    expect(bar.getAttribute('aria-label')).toMatch(/: 14\.9 of 45\.1 min$/);
    expect(bar.getAttribute('aria-valuemin')).toBe('0');
    expect(bar.getAttribute('aria-valuemax')).toBe('100');
    expect(Number(bar.getAttribute('aria-valuenow'))).toBeCloseTo(33.04, 1);
  });

  it('omits the stage line without detail or with a zero total', async () => {
    await renderBar(withDetail(null));
    expect(screen.queryByRole('progressbar', { hidden: true })).toBeNull();
    cleanup();
    FakeEventSource.instances = [];
    await renderBar(withDetail({ processed: 0, total: 0, unit: 'seconds' }));
    expect(screen.queryByRole('progressbar', { hidden: true })).toBeNull();
  });

  it('clamps progress past the total to 100', async () => {
    await renderBar(withDetail({ processed: 5000, total: 2706, unit: 'seconds' }));
    expect(screen.getByRole('progressbar', { hidden: true }).getAttribute('aria-valuenow')).toBe('100');
  });
});

describe('GlobalStatusBar pattern server hold', () => {
  beforeEach(() => retryCommunityHold.mockReset());

  const hold = (since: string) => ({
    holdUntil: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
    holdSince: since,
  });

  beforeEach(() => {
    FakeEventSource.instances = [];
    localStorage.clear();
    reloadUiPrefsFromStorage();
    markUiPrefsHydrated();
    installStatusFetch();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    cleanup();
  });

  it('shows the rate limit on an idle queue without a queue hold', async () => {
    await renderBar(makeStatus({ patternServer: hold('2026-12-01T10:00:00Z') }));
    expect(screen.getByText(/^AdSieve rate limit\. Resumes \d{1,2}:\d{2}/)).toBeDefined();
    expect(screen.queryByRole('button', { name: /status bar/ })).toBeNull();
    expect(screen.queryByText(/Paused until/)).toBeNull();
  });

  it('shows nothing when the pattern server is not held', async () => {
    const { container } = await renderBar(makeStatus({ patternServer: null }));
    expect(container.firstChild).toBeNull();
  });

  it('leaves the queue hold wording alone', async () => {
    await renderBar(makeStatus({
      patternServer: hold('2026-12-01T10:00:00Z'),
      hold: emptyHold({ queuePaused: true, holdUntil: new Date(Date.now() + 600000).toISOString() }),
    }));
    expect(screen.getByText(/^Paused until \d{1,2}:\d{2}/)).toBeDefined();
    expect(screen.getByText(/^AdSieve rate limit/)).toBeDefined();
  });

  it('drops the notice and Retry now as soon as the retry succeeds, and fires once', async () => {
    retryCommunityHold.mockResolvedValue({ cleared: true, released: 1 });
    await renderBar(makeStatus({ patternServer: hold('2026-12-01T10:00:00Z') }));
    const button = screen.getByRole('button', { name: 'Retry now' });
    await userEvent.dblClick(button);
    expect(retryCommunityHold).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/AdSieve rate limit/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Retry now' })).toBeNull();
  });

  it('hides after Dismiss and shows again for a new hold', async () => {
    await renderBar(makeStatus({ patternServer: hold('2026-12-01T10:00:00Z') }));
    act(() => { screen.getByRole('button', { name: 'Dismiss' }).click(); });
    expect(screen.queryByText(/AdSieve rate limit/)).toBeNull();
    expect(getUiPrefs().patternServerHoldDismissed).toContain('2026-12-01T10:00:00Z');
    await FakeEventSource.instances[0].emit(makeStatus({ patternServer: hold('2026-12-01T10:00:00Z') }));
    expect(screen.queryByText(/AdSieve rate limit/)).toBeNull();
    cleanup();
    FakeEventSource.instances = [];
    await renderBar(makeStatus({ patternServer: hold('2026-12-03T10:00:00Z') }));
    expect(screen.getByText(/AdSieve rate limit/)).toBeDefined();
  });

  it('waits until server preferences hydrate before showing the rate limit notice', async () => {
    localStorage.clear();
    reloadUiPrefsFromStorage();
    await renderBar(makeStatus({ patternServer: hold('2026-12-01T10:00:00Z') }));
    expect(screen.queryByText(/AdSieve rate limit/)).toBeNull();
    act(() => markUiPrefsHydrated());
    expect(screen.getByText(/AdSieve rate limit/)).toBeDefined();
  });
});
