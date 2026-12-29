import { createContext, useContext, type ReactNode } from 'react';
import type { ClusterVersion, ClusterVersionSnapshot } from './clusterVersionUxStore';

export type ClusterVersionViewState = {
  version: ClusterVersion;
  snapshot: ClusterVersionSnapshot;
  exitViewing: () => void;
};

const ClusterVersionViewContext = createContext<ClusterVersionViewState | null>(null);

export function ClusterVersionViewProvider({
  value,
  children,
}: {
  value: ClusterVersionViewState | null;
  children: ReactNode;
}) {
  return (
    <ClusterVersionViewContext.Provider value={value}>
      {children}
    </ClusterVersionViewContext.Provider>
  );
}

/** 集群页加载历史版本时返回快照；未加载时为 null。 */
export function useClusterVersionView(): ClusterVersionViewState | null {
  return useContext(ClusterVersionViewContext);
}
