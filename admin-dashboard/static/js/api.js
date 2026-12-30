// Thin client for the dashboard server. Tokens never reach the browser.
export class ApiError extends Error {
  constructor({ kind, status = 0, code = '', message = '', service = '', retryAfter = 0 }) {
    super(message || code);
    Object.assign(this, { kind, status, code, service, retryAfter });
  }
}

let onUnauthenticated = () => {};
export const setUnauthenticatedHandler = (fn) => { onUnauthenticated = fn; };
let onHostRefused = () => {};
export const setHostRefusedHandler = (fn) => { onHostRefused = fn; };

function upstreamMessage(data) {
  if (!data || typeof data !== 'object') return '';
  const reasons = Array.isArray(data.reasons) ? data.reasons.map((r) => r.message).filter(Boolean) : [];
  const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).filter(Boolean) : [];
  return [data.message, ...reasons, ...detail].filter(Boolean).join(' ');
}

async function call(method, url, body, service = '', signal) {
  const headers = { Accept: 'application/json' };
  if (method !== 'GET') headers['X-Dashboard-CSRF'] = '1';
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(url, { method, headers, signal, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError({ kind: 'network', service });
  }
  const text = await res.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (res.ok) return data;
  const fromDashboard = res.headers.get('X-Dashboard-Error') === '1';
  const err = new ApiError({
    kind: fromDashboard ? 'dashboard' : 'upstream',
    status: res.status,
    code: (data && (data.code || data.error)) || (data?.detail ? 'invalid_request' : ''),
    message: upstreamMessage(data),
    service,
    retryAfter: Number(res.headers.get('Retry-After')) || 0,
  });
  if (fromDashboard && err.code === 'unauthenticated') onUnauthenticated();
  if (res.status === 421) onHostRefused();
  throw err;
}

export function describeError(err, noun) {
  const subject = noun ? `Could not load ${noun}.` : 'Could not complete the request.';
  if (!(err instanceof ApiError)) return { headline: subject, detail: err?.message || 'Something went wrong.' };
  if (err.kind === 'network') {
    return { headline: subject, detail: 'The dashboard server did not answer. Check that it is running, then try again.' };
  }
  if (err.kind === 'dashboard') {
    return { headline: subject, detail: err.message || 'The dashboard could not reach the server.' };
  }
  const statusText = err.status ? `The server returned HTTP ${err.status}.` : 'The server returned an error.';
  return { headline: subject, detail: err.message ? `${statusText} ${err.message}` : statusText };
}

export function describeErrorText(err, noun) {
  const { headline, detail } = describeError(err, noun);
  return detail ? `${headline} ${detail}` : headline;
}

export const session = () => call('GET', '/api/session');
export const login = (password) => call('POST', '/api/login', { password });
export const logout = () => call('POST', '/api/logout');
export const getHealth = () => call('GET', '/healthz');
export const getSettings = () => call('GET', '/api/settings');
export const putSettings = (service, change) => call('PUT', `/api/settings/${service}`, change);
export const testSettings = (service) => call('POST', `/api/settings/${service}/test`);
export const getCloudflareUsage = (refresh, signal) => call('GET', `/api/cloudflare/usage${refresh ? '?refresh=1' : ''}`, undefined, 'cloudflare', signal);

function client(service) {
  const url = (path) => `/api/proxy/${service}${path}`;
  return {
    get: (path, signal) => call('GET', url(path), undefined, service, signal),
    post: (path, body = {}) => call('POST', url(path), body, service),
    put: (path, body = {}) => call('PUT', url(path), body, service),
    del: (path) => call('DELETE', url(path), undefined, service),
  };
}
export const culvert = client('culvert');
export const adsieve = client('adsieve');

export function query(params) {
  const parts = Object.entries(params).filter(([, v]) => v !== '' && v !== null && v !== undefined);
  return parts.length ? `?${new URLSearchParams(parts)}` : '';
}
