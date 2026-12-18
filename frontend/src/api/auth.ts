import { apiRequest } from './client';

export type SetupAccess = 'none' | 'token' | 'unavailable';
export type SetupTokenSource = 'env' | 'generated';
export type SetupLogLocation = 'container' | 'file' | 'console';

export interface AuthStatus {
  passwordSet: boolean;
  authenticated: boolean;
  // Missing on servers that predate first-run setup.
  setupRequired?: boolean;
  setupAccess?: SetupAccess | null;
  setupTokenSource?: SetupTokenSource | null;
  // Where a generated token is logged; missing on older servers, which log to the container.
  setupLogLocation?: SetupLogLocation | null;
  // Whether first-run setup is finished; null when not signed in, missing on older servers.
  setupComplete?: boolean | null;
}

interface LoginResponse {
  authenticated: boolean;
  message: string;
}

interface PasswordChangeResponse {
  message: string;
  passwordSet: boolean;
  apiTokensRevoked: number;
}

export async function getAuthStatus(): Promise<AuthStatus> {
  return apiRequest<AuthStatus>('/auth/status');
}

export async function login(password: string, rememberMe: boolean): Promise<LoginResponse> {
  return apiRequest<LoginResponse>('/auth/login', {
    method: 'POST',
    body: { password, rememberMe },
  });
}

export async function logout(): Promise<LoginResponse> {
  return apiRequest<LoginResponse>('/auth/logout', {
    method: 'POST',
  });
}

export async function setPassword(
  newPassword: string,
  currentPassword?: string,
  revokeApiTokens?: boolean,
  setupToken?: string
): Promise<PasswordChangeResponse> {
  return apiRequest<PasswordChangeResponse>('/auth/password', {
    method: 'PUT',
    body: {
      currentPassword: currentPassword || '',
      newPassword,
      ...(revokeApiTokens !== undefined && { revokeApiTokens }),
    },
    ...(setupToken && { headers: { 'X-MinusPod-Setup-Token': setupToken } }),
  });
}

export async function removePassword(
  currentPassword: string
): Promise<PasswordChangeResponse> {
  return apiRequest<PasswordChangeResponse>('/auth/password', {
    method: 'PUT',
    body: {
      currentPassword,
      newPassword: '',
    },
  });
}
