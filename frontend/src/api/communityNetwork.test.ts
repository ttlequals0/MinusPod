import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import {
  getNetworkSponsors, getNetworkStats, invalidateCommunityNetwork, NETWORK_SPONSORS_KEY, NETWORK_STATS_KEY,
} from './communityNetwork';

function stubFetch(body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => body,
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('community network client', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reads the sponsor list from its route', async () => {
    const body = { status: 'ok', fetchedAt: '2026-12-01T00:00:00Z', sponsors: [{ name: 'Acme', aliases: [], patterns: 3, seed: false, localSponsorId: 1 }] };
    const fetchMock = stubFetch(body);
    expect(await getNetworkSponsors()).toEqual(body);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/community-patterns/network-sponsors');
  });

  it('reads the totals from their route', async () => {
    const body = { status: 'sync_off', fetchedAt: null, stats: null };
    const fetchMock = stubFetch(body);
    expect(await getNetworkStats()).toEqual(body);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/community-patterns/network-stats');
  });

  it('invalidates both queries after a sync', () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    invalidateCommunityNetwork(qc);
    expect(spy).toHaveBeenCalledWith({ queryKey: NETWORK_SPONSORS_KEY });
    expect(spy).toHaveBeenCalledWith({ queryKey: NETWORK_STATS_KEY });
  });
});
