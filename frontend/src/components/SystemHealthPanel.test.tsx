import type { ReactElement } from 'react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { render as rtlRender, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { SystemStatus } from '../api/types';
import SystemHealthPanel, { rollupHealth } from './SystemHealthPanel';
import { btnBase } from './buttonStyles';
import { badgeBase } from './badgeStyles';
import type { LlmStatus } from '../api/types';
import { STATE_TEXT } from '../utils/culvertStatusText';
import type { CulvertState } from '../api/culvert';
import { makeFailoverProbe, makeFailoverTarget } from '../test/failover';

const requestPodpingCheck = vi.hoisted(() => vi.fn());
const getSystemStatus = vi.hoisted(() => vi.fn());
const getSettings = vi.hoisted(() => vi.fn());

const getFeedProblems = vi.hoisted(() => vi.fn());
const retryCommunityHold = vi.hoisted(() => vi.fn());

vi.mock('../api/settings', () => ({ requestPodpingCheck, getSystemStatus, getSettings }));
vi.mock('../api/community', async (importActual) => ({
  ...(await importActual<typeof import('../api/community')>()),
  retryCommunityHold,
}));
vi.mock('../api/feeds', () => ({ getFeedProblems, refreshFeed: vi.fn() }));

function render(ui: ReactElement, queryClient = new QueryClient()) {
  return {
    ...rtlRender(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>),
    queryClient,
  };
}

function status(over: Partial<SystemStatus>): SystemStatus {
  return {
    status: 'ok', version: '2.97.0', uptime: 1,
    feeds: { total: 0 }, episodes: { total: 0, byStatus: {} },
    storage: { usedMb: 0, fileCount: 0 },
    settings: { retentionDays: 0, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: '' },
    stats: { totalTimeSaved: 0, totalInputTokens: 0, totalOutputTokens: 0, totalLlmCost: 0 },
    transcriber: { available: true, backend: 'local', device: 'cpu', lastOutcome: null },
    podping: { listenerEnabled: false, allNodesDown: false, degradedSince: null, nodes: [] },
    feedRefresh: { outageDegraded: false, outageAffectedCount: 0, lastSuccessfulRefreshAt: null, nextRetryAt: null },
    ...over,
  };
}

describe('rollupHealth', () => {
  it('is healthy when nothing is wrong', () => {
    expect(rollupHealth(status({}))).toBe('healthy');
  });

  it('is critical when the transcriber is unavailable', () => {
    expect(rollupHealth(status({
      transcriber: { available: false, backend: 'local', device: 'cuda', lastOutcome: null },
    }))).toBe('critical');
  });

  it('is critical when every enabled Podping node is down', () => {
    expect(rollupHealth(status({
      podping: { listenerEnabled: true, allNodesDown: true, degradedSince: '2026-09-14T00:00:00Z',
        nodes: [{ node: 'a', consecutiveFailures: 3, lastFailureReason: 'x', lastSuccessAt: null, nextRetryAt: null }] },
    }))).toBe('critical');
  });

  it('is warning when feed refresh is degraded', () => {
    expect(rollupHealth(status({
      feedRefresh: { outageDegraded: true, outageAffectedCount: 2, lastSuccessfulRefreshAt: null, nextRetryAt: null },
    }))).toBe('warning');
  });

  it('warns when observed Podping nodes have no active connection', () => {
    expect(rollupHealth(status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'a', consecutiveFailures: 1, lastFailureReason: 'x', lastSuccessAt: null, nextRetryAt: null },
        { node: 'b', consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: null, nextRetryAt: null },
      ] },
    }))).toBe('warning');
  });

  it('does not downgrade the rollup before any Podping node is observed', () => {
    expect(rollupHealth(status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'a', consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: null, nextRetryAt: null },
        { node: 'b', consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: null, nextRetryAt: null },
      ] },
    }))).toBe('healthy');
  });

  it('keeps an existing Podping outage critical while a node check is running', () => {
    expect(rollupHealth(status({
      podping: {
        listenerEnabled: true, allNodesDown: true,
        degradedSince: '2026-09-20T00:00:00Z', nodes: [],
        check: {
          checkId: 'check-1', status: 'running', requestedAt: '2026-09-20T00:00:00Z',
          startedAt: '2026-09-20T00:00:01Z', completedAt: null,
        },
      },
    }))).toBe('critical');
  });

  it('ignores historical Podping degradation while listening is disabled', () => {
    expect(rollupHealth(status({
      podping: {
        listenerEnabled: false, allNodesDown: true,
        degradedSince: '2026-09-20T00:00:00Z', nodes: [],
      },
    }))).toBe('healthy');
  });
});

describe('SystemHealthPanel', () => {
  beforeEach(() => {
    getFeedProblems.mockReset();
    getFeedProblems.mockResolvedValue({ problems: [], count: 0, threshold: 3 });
    requestPodpingCheck.mockReset();
    getSystemStatus.mockReset();
    requestPodpingCheck.mockResolvedValue({
      checkId: 'check-1', status: 'pending', requestedAt: '2026-09-20T00:00:00Z',
      startedAt: null, completedAt: null,
    });
  });

  it('renders nothing when no health fields are present', () => {
    const { container } = render(<SystemHealthPanel sectionVisible status={status({
      transcriber: undefined, podping: undefined, feedRefresh: undefined,
    })} />);
    expect(container.innerHTML).toBe('');
  });

  it('is collapsed by default and shows the overall label', () => {
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    expect(screen.getByText('System health')).toBeDefined();
    expect(screen.getByText('Healthy')).toBeDefined();
    // Row detail is hidden until expanded.
    expect(screen.queryByText(/nodes healthy/)).toBeNull();
    expect(screen.getByRole('button', { name: /system health/i }).getAttribute('aria-expanded')).toBe('false');
  });

  it('expands to show each health row', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'a', consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: null, nextRetryAt: null },
      ] },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText('Transcriber')).toBeDefined();
    expect(screen.getByText(/0\/1 nodes healthy/)).toBeDefined();
    expect(screen.getByText('Feed refresh')).toBeDefined();
  });

  it('tints the transcriber row warning when the last transcription failed, matching the pill', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      transcriber: {
        available: true, backend: 'local', device: 'cpu',
        lastOutcome: { status: 'failed', observedAt: '2026-09-14T00:00:00Z' },
      },
    })} />);
    expect(screen.getByText('Warning')).toBeDefined();
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    const row = screen.getByText('Transcriber').parentElement?.parentElement;
    expect(row?.querySelector('span')?.className).toMatch(/bg-warning/);
  });

  it('renders the parakeet backend in the transcriber row', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      transcriber: { available: true, backend: 'parakeet', device: 'cuda', lastOutcome: null },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText(/parakeet \(cuda\), available/)).toBeDefined();
  });

  it('shows a Critical pill when the transcriber is down', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      transcriber: { available: false, backend: 'openai-api', device: null, lastOutcome: null },
    })} />);
    expect(screen.getByText('Critical')).toBeDefined();
  });

  it('shows the missing-package reason under an unavailable transcriber', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      transcriber: {
        available: false, backend: 'local', device: 'cpu', lastOutcome: null,
        reason: 'Local Whisper backend needs faster-whisper and ctranslate2',
      },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText('Local Whisper backend needs faster-whisper and ctranslate2')).toBeDefined();
  });

  it('shows only endpoint, status, and last seen in Podping details', () => {
    const lastSeen = new Date().toISOString();
    render(<SystemHealthPanel sectionVisible status={status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'api.one', selected: true, consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: lastSeen, nextRetryAt: null, httpStatus: 200, outcome: 'healthy' },
        { node: 'api.two', selected: false, consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: null, nextRetryAt: null },
      ] },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    expect(screen.getByText('api.one')).toBeDefined();
    expect(screen.getByText('HTTP 200')).toBeDefined();
    expect(screen.getByText(/Last seen/)).toBeDefined();
    expect(screen.getByText('Not checked')).toBeDefined();
    expect(screen.queryByText('Last connected')).toBeNull();
    expect(screen.getByRole('button', { name: /podping details/i }).getAttribute('aria-controls')).toBe('podping-node-details');
  });

  it('hides raw Podping diagnostics and retry details', () => {
    const reason = 'HTTPSConnectionPool(host=example.invalid):MaxRetriesExceededWithoutBreaks';
    render(<SystemHealthPanel sectionVisible status={status({
      podping: { listenerEnabled: true, allNodesDown: true, degradedSince: null, nodes: [
        { node: 'example.invalid', consecutiveFailures: 1, lastFailureReason: reason, lastSuccessAt: null, nextRetryAt: null },
      ] },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    expect(screen.getByText('Unreachable')).toBeDefined();
    expect(screen.queryByText(reason)).toBeNull();
    expect(screen.queryByText(/Retry/)).toBeNull();
  });

  it('does not call a malformed HTTP 200 response healthy', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      podping: { listenerEnabled: true, allNodesDown: true, degradedSince: null, nodes: [
        { node: 'example.invalid', consecutiveFailures: 1, lastFailureReason: 'bad json', lastSuccessAt: null, nextRetryAt: null, httpStatus: 200, outcome: 'invalid_response' },
      ] },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    expect(screen.getByText('Invalid response (HTTP 200)')).toBeDefined();
    expect(screen.queryByText('Healthy')).toBeNull();
  });

  it('keeps a healthy summary when the active node and a fallback are fresh', () => {
    const lastSeen = new Date().toISOString();
    const podping = {
      listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'active', active: true, consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: lastSeen, nextRetryAt: null, httpStatus: 200, outcome: 'healthy' as const },
        { node: 'fallback', active: false, consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: lastSeen, nextRetryAt: null, httpStatus: 200, outcome: 'healthy' as const },
        { node: 'down', active: false, consecutiveFailures: 2, lastFailureReason: 'offline', lastSuccessAt: null, nextRetryAt: null, outcome: 'unreachable' as const },
      ],
    };
    expect(rollupHealth(status({ podping }))).toBe('healthy');

    render(<SystemHealthPanel sectionVisible status={status({ podping })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    expect(screen.getByText('Active')).toBeDefined();
  });

  it('warns when the active node has no fresh fallback', () => {
    const lastSeen = new Date().toISOString();
    expect(rollupHealth(status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [
        { node: 'active', active: true, consecutiveFailures: 0, lastFailureReason: null, lastSuccessAt: lastSeen, nextRetryAt: null, httpStatus: 200, outcome: 'healthy' },
      ] },
    }))).toBe('warning');
  });

  it('places the compact check action beside the Podping details trigger', () => {
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    const details = screen.getByRole('button', { name: /podping details/i });
    const check = screen.getByRole('button', { name: 'Check now' });

    expect(check.parentElement).toBe(details.parentElement);
    expect(details.contains(check)).toBe(false);
    expect(check.className).toContain('min-h-11');
    expect(check.firstElementChild?.className).toContain(btnBase);
  });

  it('offers a manual check while automatic listening is disabled', async () => {
    let finishRequest: ((value: Awaited<ReturnType<typeof requestPodpingCheck>>) => void) | undefined;
    requestPodpingCheck.mockImplementationOnce(() => new Promise((resolve) => {
      finishRequest = resolve;
    }));
    const current = status({});
    const queryClient = new QueryClient();
    queryClient.setQueryData(['status'], current);
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    render(<SystemHealthPanel sectionVisible status={current} />, queryClient);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Check now' }));

    expect(requestPodpingCheck).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: 'Checking...' }).hasAttribute('disabled')).toBe(true);
    finishRequest?.({
      checkId: 'check-1', status: 'pending', requestedAt: '2026-09-20T00:00:00Z',
      startedAt: null, completedAt: null,
    });
    await waitFor(() => {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['status'] });
      expect((queryClient.getQueryData<SystemStatus>(['status']))?.podping?.check?.checkId).toBe('check-1');
    });
  });

  it('renders a newer authoritative check after its own request completes', async () => {
    const first = status({});
    const queryClient = new QueryClient();
    queryClient.setQueryData(['status'], first);
    const view = render(<SystemHealthPanel sectionVisible status={first} />, queryClient);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Check now' }));
    await waitFor(() => expect(requestPodpingCheck).toHaveBeenCalledOnce());

    const newer = status({
      podping: {
        listenerEnabled: false, allNodesDown: false, degradedSince: null, nodes: [],
        check: {
          checkId: 'check-2', status: 'error', requestedAt: '2026-09-20T00:01:00Z',
          startedAt: null, completedAt: null, message: 'Newer check failed.',
        },
      },
    });
    view.rerender(
      <QueryClientProvider client={queryClient}>
        <SystemHealthPanel sectionVisible status={newer} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole('alert').textContent).toBe('Newer check failed.');
  });

  it('summarizes a completed manual check while automatic listening is disabled', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      podping: {
        listenerEnabled: false, allNodesDown: true,
        degradedSince: '2026-09-19T00:00:00Z', nodes: [],
        check: {
          checkId: 'check-1', status: 'completed', requestedAt: '2026-09-20T00:00:00Z',
          startedAt: '2026-09-20T00:00:01Z', completedAt: '2026-09-20T00:00:02Z',
          healthyNodes: 3, totalNodes: 4,
        },
      },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText(/3\/4 nodes healthy/)).toBeDefined();
    expect(screen.queryByText(/degraded since/i)).toBeNull();
    expect(screen.queryByText(/all 0 nodes down/i)).toBeNull();
  });

  it('shows a backend check error without claiming success', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      podping: {
        listenerEnabled: false, allNodesDown: false, degradedSince: null, nodes: [],
        check: { checkId: 'check-1', status: 'error', requestedAt: '2026-09-20T00:00:00Z', startedAt: null, completedAt: null, message: 'Leader unavailable.' },
      },
    })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    expect(screen.getByRole('alert').textContent).toBe('Leader unavailable.');
    expect(screen.queryByText(/check complete/i)).toBeNull();
  });

  it('shows the request error returned when a manual check cannot start', async () => {
    requestPodpingCheck.mockRejectedValue(new Error('Podping monitor leader is unavailable.'));
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    fireEvent.click(screen.getByRole('button', { name: /podping details/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Check now' }));

    expect((await screen.findByRole('alert')).textContent).toBe('Podping monitor leader is unavailable.');
  });
});

describe('SystemHealthPanel: house recipes', () => {
  it('uses the shared badge shape and tint on the rollup pill', () => {
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    const pill = screen.getByText('Healthy');
    expect(pill.className).toContain(badgeBase);
    expect(pill.className).toContain('bg-success/20');
    expect(pill.className).toContain('text-success-on-tint');
  });

  it('gives the panel a card radius and the header a 44px tap target', () => {
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    const trigger = screen.getByRole('button', { name: /system health/i });
    expect(trigger.className).toContain('min-h-[44px]');
    expect(trigger.parentElement?.className).toContain('rounded-lg');
  });
});

describe('SystemHealthPanel: failover', () => {
  const idle = makeFailoverTarget();
  const probe = makeFailoverProbe();
  const failover = (llmA: boolean) => ({
    targets: {
      'llm-a': llmA ? makeFailoverTarget({ active: true, source: 'auto', since: '2026-10-05T00:00:00Z' }) : idle,
      'llm-b': idle,
      transcriber: idle,
    },
    probes: {
      'llm-a': probe, 'llm-b': probe, 'llm-failover': probe, transcriber: probe, 'transcriber-failover': probe,
    },
  });

  it('reads all providers on their own config while nothing is failed over', () => {
    render(<SystemHealthPanel sectionVisible status={status({ failover: failover(false) })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText('All providers on their own config')).toBeDefined();
    expect(rollupHealth(status({ failover: failover(false) }))).toBe('healthy');
  });

  it('names the failed-over target and warns in the rollup', () => {
    render(<SystemHealthPanel sectionVisible status={status({ failover: failover(true) })} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(screen.getByText('Provider A on failover')).toBeDefined();
    expect(rollupHealth(status({ failover: failover(true) }))).toBe('warning');
  });

  it('shows a failing feed count on the header and lists the feeds when open', async () => {
    getFeedProblems.mockResolvedValue({
      count: 1, threshold: 3,
      problems: [{
        slug: 'a', title: 'Example Podcast', host: 'https://feed.example.com', consecutiveFailures: 3,
        errorKind: 'dns', message: 'The host name could not be found.', detail: null,
        failingSince: null, lastSuccessAt: null, nextRetryAt: null,
      }],
    });
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    expect((await screen.findByLabelText('1 failing feed')).textContent).toBe('1');
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(await screen.findByText('The host name could not be found.')).toBeDefined();
  });

  it('shows no badge while every feed refreshes', async () => {
    getFeedProblems.mockResolvedValue({ problems: [], count: 0, threshold: 3 });
    render(<SystemHealthPanel sectionVisible status={status({})} />);
    fireEvent.click(screen.getByRole('button', { name: /system health/i }));
    expect(await screen.findByText('No feeds are failing.')).toBeDefined();
    expect(screen.queryByLabelText(/failing feed/)).toBeNull();
  });
});

describe('SystemHealthPanel: pattern server', () => {
  const server = (over = {}) => ({
    mode: 'contribute' as const, reachable: true, checkedAt: '2026-12-01T10:00:00Z',
    lastSuccessAt: '2026-12-01T09:00:00Z', lastChanged: 3, holdUntil: null, holdSince: null,
    outboxCount: 0, contractCompatible: null, writesPaused: false, ...over,
  });
  const open = () => fireEvent.click(screen.getByRole('button', { name: /system health/i }));

  const expand = () => fireEvent.click(screen.getByRole('button', { name: 'AdSieve details' }));
  const lines = () => Array.from(document.getElementById('adsieve-details')!.children).map((el) => el.textContent);

  it('collapsed shows only the summary', () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server({ outboxCount: 2 }) })} />);
    open();
    const toggle = screen.getByRole('button', { name: 'AdSieve details' });
    expect(toggle.textContent).toBe('AdSieve receiving and contributing');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(document.getElementById('adsieve-details')).toBeNull();
    expect(screen.queryByText(/waiting to send/)).toBeNull();
  });

  it('expands to one element per fact, in order', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      patternServer: server({ outboxCount: 1, holdUntil: '2026-12-02T00:00:00Z', contractCompatible: false }),
    })} />);
    open();
    expand();
    const got = lines();
    expect(got).toHaveLength(6);
    expect(got[0]).toMatch(/^Reachable, checked /);
    expect(got[1]).toMatch(/^Last sync .*, 3 patterns changed$/);
    expect(got[2]).toBe('1 waiting to send');
    expect(got[3]).toMatch(/^Rate limited, votes and submissions resume /);
    expect(got[4]).toBe('Submitting and voting paused, the server uses a different API version');
    expect(got[5]).toBe('Retry now');
  });

  it('names each attention state in the summary, pause first, then hold, then unreachable', () => {
    const summary = () => screen.getByRole('button', { name: 'AdSieve details' }).textContent;
    const hold = '2026-12-02T00:00:00Z';
    const { unmount } = render(<SystemHealthPanel sectionVisible status={status({
      patternServer: server({ reachable: false, holdUntil: hold, contractCompatible: false }),
    })} />);
    open();
    expect(summary()).toBe('AdSieve receiving and contributing; sending paused');
    unmount();
    for (const [over, text] of [
      [{ reachable: false, holdUntil: hold }, 'rate limited'],
      [{ reachable: false }, 'not reachable'],
    ] as const) {
      const r = render(<SystemHealthPanel sectionVisible status={status({ patternServer: server(over) })} />);
      open();
      expect(summary()).toBe(`AdSieve receiving and contributing; ${text}`);
      r.unmount();
    }
  });

  it('shows no waiting line when receive-only', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      patternServer: server({ mode: 'receive', outboxCount: 4 }),
    })} />);
    open();
    expand();
    expect(screen.getByRole('button', { name: 'AdSieve details' }).textContent).toBe('AdSieve receiving');
    expect(lines().some((l) => /waiting/.test(l!))).toBe(false);
  });

  it('says the server is not reachable with the check time', () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server({ reachable: false }) })} />);
    open();
    expand();
    expect(lines()[0]).toMatch(/^Not reachable, checked /);
  });

  it('adds the reason when the server answered but is unhealthy', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      patternServer: server({ reachable: false, reachableDetail: 'the server answered 500' }),
    })} />);
    open();
    expand();
    expect(lines()[0]).toMatch(/^Not reachable, checked .*: the server answered 500$/);
  });

  it('shows the database reason from the readiness check', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      patternServer: server({ reachable: false, reachableDetail: "the server's database is not answering" }),
    })} />);
    open();
    expand();
    expect(lines()[0]).toMatch(/^Not reachable, checked .*: the server's database is not answering$/);
  });

  it('says not checked yet rather than reachable before any check', () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server({ reachable: null, checkedAt: null }) })} />);
    open();
    expand();
    expect(lines()[0]).toBe('Not checked yet');
    expect(lines().some((l) => /^Reachable/.test(l!))).toBe(false);
  });

  it('toggles from the keyboard-activated button and wires aria-controls', () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server() })} />);
    open();
    const toggle = screen.getByRole('button', { name: 'AdSieve details' });
    expect(toggle.getAttribute('aria-controls')).toBe('adsieve-details');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(document.getElementById('adsieve-details')).not.toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
  });

  it('hides the row while the pattern server is off', () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: null })} />);
    open();
    expect(screen.queryByText('AdSieve')).toBeNull();
  });

  it('leaves the Podping toggle markup unchanged', () => {
    render(<SystemHealthPanel sectionVisible status={status({
      podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [] } as SystemStatus['podping'],
    })} />);
    open();
    const toggle = screen.getByRole('button', { name: 'Podping details' });
    expect(toggle.getAttribute('aria-controls')).toBe('podping-node-details');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.className).toContain('min-w-[7rem] flex-1 text-left');
    expect(toggle.textContent).toMatch(/^Podping /);
  });

  it('never changes the overall rollup', () => {
    const down = status({ patternServer: server({ reachable: false, holdUntil: '2026-12-02T00:00:00Z' }) });
    expect(rollupHealth(down)).toBe('healthy');
    render(<SystemHealthPanel sectionVisible status={down} />);
    expect(screen.getByText('Healthy')).toBeDefined();
  });
});

describe('SystemHealthPanel: server check', () => {
  const server = (over = {}) => ({
    mode: 'receive' as const, reachable: true, checkedAt: '2026-12-01T10:00:00Z', lastSuccessAt: null,
    lastChanged: null, holdUntil: null, holdSince: null, outboxCount: 0, contractCompatible: null,
    writesPaused: false, ...over,
  });
  const open = () => fireEvent.click(screen.getByRole('button', { name: /system health/i }));

  beforeEach(() => {
    getFeedProblems.mockResolvedValue({ problems: [], count: 0, threshold: 3 });
    getSystemStatus.mockReset();
    getSystemStatus.mockResolvedValue(status({
      patternServer: server({ reachable: false, reachableDetail: 'timed out' }),
    }));
  });

  it('sends nothing while the panel is closed', async () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server() })} />);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getSystemStatus).not.toHaveBeenCalled();
  });

  it('asks for a check once opened and shows the result', async () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: server() })} />);
    open();
    await waitFor(() => expect(getSystemStatus).toHaveBeenCalledWith({ probe: true }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'AdSieve details' }).textContent)
      .toBe('AdSieve receiving; not reachable'));
  });

  it('sends nothing while the host section is collapsed', async () => {
    render(<SystemHealthPanel sectionVisible={false} status={status({ patternServer: server() })} />);
    open();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getSystemStatus).not.toHaveBeenCalled();
  });

  it('sends nothing when no AdSieve choice was made', async () => {
    render(<SystemHealthPanel sectionVisible status={status({ patternServer: null })} />);
    open();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getSystemStatus).not.toHaveBeenCalled();
  });

  it('drops the rate limit and Retry now after a successful retry but keeps reachability and last sync, with probe data', async () => {
    const patternServer = (hold: string | null) => ({
      mode: 'receive' as const, reachable: true, reachableDetail: null,
      checkedAt: '2026-09-20T00:00:00Z', lastSuccessAt: '2026-09-19T00:00:00Z', lastChanged: 3,
      holdUntil: hold, holdSince: hold, outboxCount: 0, contractCompatible: true, writesPaused: false,
    });
    const held = '2999-01-01T12:00:00Z';
    getSystemStatus.mockResolvedValue(status({ patternServer: patternServer(held) }));
    let retried = false;
    retryCommunityHold.mockImplementation(async () => { retried = true; return { cleared: true, released: 1 }; });
    function Harness() {
      const { data } = useQuery({
        queryKey: ['status'],
        queryFn: async () => status({ patternServer: patternServer(retried ? null : held) }),
        staleTime: Infinity,
      });
      return data ? <SystemHealthPanel sectionVisible status={data} /> : null;
    }
    const client = new QueryClient();
    render(<Harness />, client);
    fireEvent.click(await screen.findByRole('button', { name: /system health/i }));
    fireEvent.click(await screen.findByRole('button', { name: /adsieve details/i }));
    await waitFor(() => expect(getSystemStatus).toHaveBeenCalledWith({ probe: true }));
    await waitFor(() => expect(client.getQueryData(['status-probe'])).toBeDefined());
    expect(screen.getByText(/Rate limited, votes and submissions resume/)).toBeDefined();
    fireEvent.click(screen.getByRole('button', { name: 'Retry now' }));
    await waitFor(() => expect(screen.queryByText(/Rate limited, votes and submissions resume/)).toBeNull());
    expect(screen.queryByRole('button', { name: 'Retry now' })).toBeNull();
    expect(screen.getByText(/Reachable, checked/)).toBeDefined();
    expect(screen.getByText(/Last sync/)).toBeDefined();
  });
});

describe('LLM provider row', () => {
  const llm = (over: Partial<LlmStatus> = {}): LlmStatus => ({
    configured: true, provider: 'anthropic', model: 'claude-sonnet-5',
    breaker: { state: 'closed', retryAfterSeconds: null },
    lastCall: { at: new Date(Date.now() - 2 * 3600_000).toISOString(), outcome: 'success', provider: 'anthropic', model: 'claude-sonnet-5', errorClass: null },
    reviewer: { enabled: true, canRun: true, recommended: false },
    ...over,
  });
  const open = (value: LlmStatus | undefined) => {
    getFeedProblems.mockResolvedValue({ count: 0, feeds: [] });
    render(<SystemHealthPanel status={status({ llm: value })} sectionVisible />);
    fireEvent.click(screen.getByText('System health'));
  };

  it('shows provider, model and the last successful call, healthy', () => {
    open(llm());
    expect(screen.getByText('LLM provider')).toBeDefined();
    expect(screen.getByText(/Anthropic, claude-sonnet-5, last call succeeded 2h ago/)).toBeDefined();
    expect(screen.getByText('Ad reviewer: on')).toBeDefined();
    expect(screen.getByText('Healthy')).toBeDefined();
    expect(rollupHealth(status({ llm: llm() }))).toBe('healthy');
  });

  it('is neutral before the first call and keeps the badge healthy', () => {
    open(llm({ lastCall: null }));
    expect(screen.getByText(/no calls yet/)).toBeDefined();
    expect(rollupHealth(status({ llm: llm({ lastCall: null }) }))).toBe('healthy');
  });

  it('warns on a failed last call and names the error class only', () => {
    const failed = llm({ lastCall: { at: new Date(Date.now() - 300_000).toISOString(), outcome: 'failure', provider: 'anthropic', model: 'm', errorClass: 'RateLimitError' } });
    open(failed);
    expect(screen.getByText(/last call failed 5m ago \(RateLimitError\)/)).toBeDefined();
    expect(screen.getByText('Warning')).toBeDefined();
    expect(rollupHealth(status({ llm: failed }))).toBe('warning');
  });

  it('warns with the retry time while the breaker is open', () => {
    const tripped = llm({ breaker: { state: 'open', retryAfterSeconds: 45 } });
    open(tripped);
    expect(screen.getByText(/circuit breaker open, retry in 45s/)).toBeDefined();
    expect(rollupHealth(status({ llm: tripped }))).toBe('warning');
  });

  it('says the breaker is testing when half open', () => {
    open(llm({ breaker: { state: 'half_open', retryAfterSeconds: null } }));
    expect(screen.getByText(/circuit breaker testing/)).toBeDefined();
  });

  it('shows not configured as neutral with no reviewer line', () => {
    const none = llm({ configured: false, provider: null, model: null, breaker: null, lastCall: null, reviewer: { enabled: true, canRun: false, recommended: false } });
    open(none);
    expect(screen.getByText(/not configured/)).toBeDefined();
    expect(screen.queryByText(/Ad reviewer/)).toBeNull();
    expect(rollupHealth(status({ llm: none }))).toBe('healthy');
  });

  it('recommends turning the reviewer on only when it can run and is off', () => {
    open(llm({ reviewer: { enabled: false, canRun: true, recommended: true } }));
    expect(screen.getByText('Ad reviewer: off. Turning it on is recommended.')).toBeDefined();
    expect(screen.queryByText('off (recommended)')).toBeNull();
  });

  it('says only off when the reviewer cannot run', () => {
    open(llm({ reviewer: { enabled: false, canRun: false, recommended: false } }));
    expect(screen.getByText('Ad reviewer: off')).toBeDefined();
  });
});

describe('Culvert row', () => {
  const culvert = (enabled: boolean, state: CulvertState) => ({
    enabled,
    status: { state, lastError: null, lastConnectedAt: null, idleExpiryDays: null, rotationPending: false, addPage: false, expiresAt: null, rotation: null },
  });
  const open = (c: ReturnType<typeof culvert> | undefined) => {
    getSettings.mockResolvedValue({});
    getFeedProblems.mockResolvedValue({ count: 0, feeds: [] });
    render(<SystemHealthPanel status={status({ culvert: c })} sectionVisible />);
    fireEvent.click(screen.getByText('System health'));
  };

  const states = Object.keys(STATE_TEXT) as Array<keyof typeof STATE_TEXT>;
  it.each(states)('shows the %s state and its message while Culvert is on', (state) => {
    open(culvert(true, state));
    expect(screen.getByText('Culvert')).toBeDefined();
    expect(screen.getByText(STATE_TEXT[state].label, { exact: false })).toBeDefined();
    expect(screen.getByText(STATE_TEXT[state].message)).toBeDefined();
  });

  it('shows nothing about Culvert while it is off or not reported', () => {
    open(culvert(false, 'disabled'));
    expect(screen.queryByText('Culvert')).toBeNull();
  });

  it('still renders the panel when only culvert status is present', () => {
    getFeedProblems.mockResolvedValue({ count: 0, feeds: [] });
    render(
      <SystemHealthPanel
        sectionVisible
        status={{
          status: 'ok',
          version: '2.105.0',
          uptime: 1,
          feeds: { total: 0 },
          episodes: { total: 0, byStatus: {} },
          storage: { usedMb: 0, fileCount: 0 },
          settings: { retentionDays: 0, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: '' },
          stats: { totalTimeSaved: 0, totalInputTokens: 0, totalOutputTokens: 0, totalLlmCost: 0 },
          culvert: culvert(true, 'connected'),
        }}
      />,
    );
    expect(screen.getByRole('button', { name: /system health/i })).toBeDefined();
  });

  it('warns overall for a Culvert problem, not for a connection or a passing reconnect', () => {
    expect(rollupHealth(status({ culvert: culvert(true, 'secret_rejected') }))).toBe('warning');
    expect(rollupHealth(status({ culvert: culvert(true, 'offline') }))).toBe('warning');
    expect(rollupHealth(status({ culvert: culvert(true, 'reconnecting') }))).toBe('healthy');
    expect(rollupHealth(status({ culvert: culvert(true, 'connected') }))).toBe('healthy');
    expect(rollupHealth(status({ culvert: culvert(false, 'disabled') }))).toBe('healthy');
  });
});
