/** Same-origin handoff consumed by User Web, independently of platform tokens. */
export interface FederationAccessToken {
  connection_id: string;
  user_id: string;
  access_token: string;
  token_type: string;
}

const FEDERATION_KEY = 'openjiuwen_federation';
export const OIDC_CONNECTION_KEY = 'openjiuwen_oidc_connection';

// This hint only controls the next interactive prompt. Token handoff can be disabled.
const CONNECTION_KEY = 'openjiuwen_manager_login_connection';
export const PENDING_SERVER_CONNECTION = 'openjiuwen_manager_pending_connection';

export function isCurrentConnection(connectionId: string): boolean {
  const current = localStorage.getItem(CONNECTION_KEY);
  if (current) return current === connectionId;
  // Sessions created before this hint was introduced can still identify their provider.
  const stored = localStorage.getItem(FEDERATION_KEY);
  if (!stored) return localStorage.getItem(OIDC_CONNECTION_KEY) === connectionId;
  try {
    return JSON.parse(stored)?.connection_id === connectionId;
  } catch {
    return false;
  }
}

export function setLoginConnection(connectionId?: string | null): void {
  sessionStorage.removeItem(PENDING_SERVER_CONNECTION);
  if (connectionId) localStorage.setItem(CONNECTION_KEY, connectionId);
  else localStorage.removeItem(CONNECTION_KEY);
}

export function setFederationToken(federation?: FederationAccessToken): void {
  if (federation) localStorage.setItem(FEDERATION_KEY, JSON.stringify(federation));
  else localStorage.removeItem(FEDERATION_KEY);
}

export function clearFederationSession(): void {
  localStorage.removeItem(FEDERATION_KEY);
}
