import type { QueryClient } from '@tanstack/react-query';
import { apiRequest } from './client';

export const NETWORK_SPONSORS_KEY = ['communityNetworkSponsors'] as const;
export const NETWORK_STATS_KEY = ['communityNetworkStats'] as const;

// not_fetched arrives with the next sync; sync_off and server_too_old are settings and server states.
export type NetworkStatus = 'ok' | 'sync_off' | 'server_too_old' | 'not_fetched';

export interface NetworkSponsor {
  name: string;
  aliases: string[];
  patterns: number;
  seed: boolean;
  // The local known sponsor matching by canonical name, lowest id when several do.
  localSponsorId: number | null;
}

export interface NetworkSponsorList {
  status: NetworkStatus;
  fetchedAt: string | null;
  sponsors: NetworkSponsor[];
}

export interface NetworkStats {
  patterns: number;
  byTier: Record<string, number>;
  byCategory: Record<string, number>;
  sponsors: number;
  shows: number;
  contributors: number;
  // Instances with a pattern or vote the server accepted; null when the server does not report it.
  activeUsers: number | null;
  addedPerDay: { date: string; patterns: number }[];
  latestChange: { seq: number; at: string | null };
  serverVersion: string;
  contractVersion: string;
}

export interface NetworkStatsResponse {
  status: NetworkStatus;
  fetchedAt: string | null;
  stats: NetworkStats | null;
}

export async function getNetworkSponsors(): Promise<NetworkSponsorList> {
  return apiRequest<NetworkSponsorList>('/community-patterns/network-sponsors');
}

export async function getNetworkStats(): Promise<NetworkStatsResponse> {
  return apiRequest<NetworkStatsResponse>('/community-patterns/network-stats');
}

// A sync stores a fresh list and totals.
export function invalidateCommunityNetwork(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: NETWORK_SPONSORS_KEY });
  queryClient.invalidateQueries({ queryKey: NETWORK_STATS_KEY });
}
