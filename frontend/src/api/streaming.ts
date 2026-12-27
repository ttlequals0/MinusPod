import { apiRequest } from './client';

export const STREAM_STATES = [
  'fetching', 'streaming', 'waiting', 'paused', 'done', 'error', 'cancelled', 'unknown',
] as const;

export type StreamState = (typeof STREAM_STATES)[number];

export interface StreamRun {
  episodeId: string;
  slug: string;
  title: string;
  feed: string;
  state: string;
  duration: number | null;
  outputSeconds: number | null;
  adsRemoved: number | null;
  adsSeconds: number | null;
  endedAt?: string | null;
  followupQueued?: boolean;
  error: string | null;
}

export async function getStreamingStreams(
  filter?: { slug: string; episodeId: string },
): Promise<{ streams: StreamRun[] }> {
  const query = filter ? `?${new URLSearchParams(filter)}` : '';
  return apiRequest<{ streams: StreamRun[] }>(`/streaming/streams${query}`);
}
