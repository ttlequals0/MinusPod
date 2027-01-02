import { apiRequest } from './client';

export type MediaAddressSource = 'env' | 'saved' | 'none';

export interface MediaAddressSettings {
  mediaAddress: { value: string | null; source: MediaAddressSource };
  sendFeedKeys: boolean;
}

export type MediaAddressTestResult = {
  result: 'ok' | 'mismatch' | 'unreachable' | 'no_file' | 'not_set';
  unreachable?: 'media' | 'server';
  differs?: Array<'status' | 'type' | 'length'>;
};

export const MEDIA_ADDRESS_QUERY_KEY = ['settings', 'media-address'] as const;

export const getMediaAddress = () => apiRequest<MediaAddressSettings>('/settings/media-address');

export const saveMediaAddress = (body: { mediaAddress?: string | null; sendFeedKeys?: boolean }) =>
  apiRequest<MediaAddressSettings>('/settings/media-address', { method: 'PUT', body });

export const testMediaAddress = () =>
  apiRequest<MediaAddressTestResult>('/settings/media-address/test', { method: 'POST', retry: false });
