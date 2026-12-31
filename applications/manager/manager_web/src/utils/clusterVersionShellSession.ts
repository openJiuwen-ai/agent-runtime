import type { ClusterVersion } from '../types/clusterVersion';

/** 同一集群内切换工作台 / 详情页签时，ClusterVersionShell 会重挂；查看态按集群保留。 */
export type ClusterVersionShellSession = {
  historyOpen: boolean;
  selectedVersion: string | null;
  draftEditing: boolean;
  viewingVersion: string | null;
  viewing: ClusterVersion | null;
};

const sessions = new Map<string, ClusterVersionShellSession>();

export function readClusterVersionShellSession(
  instanceId: string,
): ClusterVersionShellSession | null {
  if (!instanceId) return null;
  return sessions.get(instanceId) ?? null;
}

export function writeClusterVersionShellSession(
  instanceId: string,
  session: ClusterVersionShellSession,
): void {
  if (!instanceId) return;
  sessions.set(instanceId, session);
}
