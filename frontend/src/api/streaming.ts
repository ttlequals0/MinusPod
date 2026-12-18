import { apiRequest } from './client';

export interface StreamRun {
  episodeId: string;
  slug: string;
  title: string;
  feed: string;
  state: string;
  duration: number | null;
  outputSeconds: number | null;
  inputPos: number | null;
  adsRemoved: number | null;
  adsSeconds: number | null;
  error: string | null;
}

export async function getStreamingStreams(): Promise<{ streams: StreamRun[] }> {
  return apiRequest<{ streams: StreamRun[] }>('/streaming/streams');
}
