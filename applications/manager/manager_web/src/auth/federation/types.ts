export interface FederationConnection {
  connection_id: string;
  name: string;
  surface?: 'manager' | 'user' | 'manager,user' | null;
  flow: 'server_code' | 'browser_pkce';
}

export interface FederationConfiguration {
  connection_id: string;
  flow: 'browser_pkce';
  authority: string;
  client_id: string;
  scope: string;
  automatic_silent_renew: boolean;
}
