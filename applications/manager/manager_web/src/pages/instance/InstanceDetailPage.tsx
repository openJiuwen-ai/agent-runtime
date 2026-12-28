import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAsync } from '../../hooks/useAsync';
import { InstanceApi, ApiError } from '../../services/api';
import { useRouter } from '../../router';
import { bumpGuideRevision } from '../../stores/guideStore';
import { toast } from '../../stores/uiStore';
import { isValidHttpUrl } from '../../utils/url';
import { InstanceDetailPanel } from './instanceDetailPanel/instanceDetailPanel';
import { InstanceAccessPanel } from './instanceAccessPanel/InstanceAccessPanel';
import { InstanceAgentResourceTab } from './instanceResourcePanel/InstanceAgentResourceTab';
import { InstanceServiceResourceTab } from './instanceResourcePanel/InstanceServiceResourceTab';
import { WorkspaceNote } from '../../components/WorkspaceNote';
import { ClusterWorkspaceNavigation, type ClusterWorkspaceSection } from '../../components/ClusterWorkspaceNavigation';
import { MemoryServicePanel } from './MemoryServicePanel';
import { ClusterVersionShell } from '../../components/ClusterVersionControls';
import { ClusterOtherSettingsPanel } from './ClusterOtherSettingsPanel';
import './instanceDetailPanel/ConnectivityCard.css';

export type InstancePageTab = 'access' | 'agentResources' | 'serviceResources' | 'memoryService' | 'otherSettings' | 'status';

interface Props {
  instanceId: string;
  tab?: InstancePageTab;
}

const HOST_MAX = 512;

export function InstanceDetailPage({ instanceId, tab = 'access' }: Props) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith('zh');
  const instance = useAsync(() => InstanceApi.get(instanceId), [instanceId]);
  const componentStatus = useAsync(
    () => (tab === 'status' ? InstanceApi.componentStatus(instanceId) : Promise.resolve(null)),
    [instanceId, tab],
  );
  const { navigate } = useRouter();
  const [probing, setProbing] = useState(false);
  const [checkResult, setCheckResult] = useState('');
  const [savingHosts, setSavingHosts] = useState(false);

  const tabContext: Record<string, { title: string; body: string }> = {
    access: {
      title: t('instanceDetail.startWithWhoCanEnterThis'),
      body: t('instanceDetail.allowUsersOrOrganizationsIntoThis'),
    },
    status: {
      title: t('instanceDetail.confirmConnectivityBeforeValidatingConfiguration'),
      body: t('instanceDetail.healthChecksShowManagementConnectivityAgent'),
    },
    agentResources: {
      title: t('instanceDetail.chooseTheAgentResourcesForThis'),
      body: t('instanceDetail.agentsAreReusableDefinitionsAndOnly'),
    },
    serviceResources: {
      title: t('instanceDetail.chooseTheRuntimeResourcesForAgents'),
      body: t('instanceDetail.runtimeProfilesAreReusableDefinitionsAnd'),
    },
    memoryService: {
      title: zh ? '配置生效范围' : 'Configuration scope',
      body: zh ? '单 Pod 覆盖优先于集群默认值。Deployment 临时覆盖随 Pod 销毁而结束。' : 'Pod overrides take precedence. Deployment overrides expire with the original Pod.',
    },
    otherSettings: {
      title: t('instanceDetail.manageClusterPoliciesInOnePlace'),
      body: t('instanceDetail.useTheDirectoryToFindLogging'),
    },
  };
  const context = tabContext[tab] ?? tabContext.access;

  const saveConnectivity = async (patch: { gateway_host?: string; runtime_host?: string }) => {
    const gateway = (patch.gateway_host ?? instance.data?.gateway_host ?? '').trim();
    const runtime = (patch.runtime_host ?? instance.data?.runtime_host ?? '').trim();
    const requiredChecks: { label: string; invalid: boolean }[] = [
      { label: t('instanceForm.gatewayHost'), invalid: !gateway },
      { label: t('instanceForm.runtimeHost'), invalid: !runtime },
    ];
    const missing = requiredChecks.find((item) => item.invalid);
    if (missing) {
      toast('warn', t('instanceForm.fieldRequired', { field: missing.label }));
      return false;
    }
    const hostsToValidate: { value: string; field: string }[] = [
      { value: gateway, field: t('instanceForm.gatewayHost') },
      { value: runtime, field: t('instanceForm.runtimeHost') },
    ];
    for (const host of hostsToValidate) {
      if (!isValidHttpUrl(host.value)) {
        toast('warn', t('instanceForm.hostInvalid', { field: host.field }));
        return false;
      }
    }
    if (gateway.length > HOST_MAX || runtime.length > HOST_MAX) {
      toast('warn', t('instanceDetail.hostTooLong'));
      return false;
    }
    setSavingHosts(true);
    try {
      await InstanceApi.update(instanceId, {
        gateway_host: gateway,
        runtime_host: runtime,
      });
      toast('success', t('success.saved'));
      await instance.reload();
      bumpGuideRevision();
      return true;
    } catch (e) {
      toast('danger', t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }));
      return false;
    } finally {
      setSavingHosts(false);
    }
  };

  const checkConnectivity = async () => {
    if (probing) return;
    setProbing(true);
    setCheckResult('');
    try {
      const result = await InstanceApi.probeHealth();
      setCheckResult(
        t('instanceDetail.refreshedProbedEndpointsSkippedAndUpdated', { probed: result.probed, skipped: result.skipped }),
      );
    } catch (cause) {
      toast('danger', t('instanceDetail.connectivityCheckFailed', { detail: cause instanceof ApiError ? cause.detail : (cause as Error).message, message: (cause as Error).message }));
    } finally {
      // 探活失败也要刷新本地实例/组件数据（刷新语义，不因 probe 失败卡住旧状态）
      try {
        await instance.reload();
        await componentStatus.reload();
      } catch {
        /* reload 失败已由各自 hook 暴露；此处不二次 toast */
      }
      setProbing(false);
    }
  };

  const sections: Record<InstancePageTab, ClusterWorkspaceSection> = {
    access: 'access',
    agentResources: 'agent-resources',
    serviceResources: 'service-resources',
    memoryService: 'memory-service',
    otherSettings: 'other-settings',
    status: 'status',
  };
  const section = sections[tab];
  if (instance.loading && !instance.data) return <div className="card">{t('common.loading')}</div>;
  if (instance.error || !instance.data) {
    return (
      <div className="card text-danger" role="alert">
        {instance.error || t('common.empty')}
        <button className="btn ml-3" onClick={() => void instance.reload()}>
          {t('common.refresh')}
        </button>
        <button className="btn ml-2" onClick={() => navigate('/instances')}>
          {t('clusterWizard.common.returnToClusters')}
        </button>
      </div>
    );
  }

  const clusterName = instance.data?.cluster_name ?? instanceId;
  const clusterDescription = instance.data?.description ?? '';

  return (
    <ClusterVersionShell
      instanceId={instanceId}
      clusterName={clusterName}
      header={({ actions, effectiveVersion, draftDirty }) => (
        <ClusterWorkspaceNavigation
          instanceId={instanceId}
          name={clusterName}
          description={clusterDescription}
          section={section}
          onMetaSaved={() => void instance.reload()}
          effectiveVersion={effectiveVersion}
          draftDirty={draftDirty}
          extraActions={actions}
        />
      )}
    >
      <div className={`cluster-detail-page cluster-detail-page--${tab} flex min-w-0 flex-col gap-4`}>
        <div className="cluster-detail-body w-full min-w-0">
          {tab === 'otherSettings' ? (
            <ClusterOtherSettingsPanel instanceId={instanceId} />
          ) : (
            <>
              {tab === 'memoryService' && <MemoryServicePanel key={instanceId} id={instanceId} />}
              {tab === 'access' && <InstanceAccessPanel instanceId={instanceId} />}
              {tab === 'agentResources' && <InstanceAgentResourceTab instanceId={instanceId} />}
              {tab === 'serviceResources' && <InstanceServiceResourceTab instanceId={instanceId} />}
              {tab === 'status' && (
                <InstanceDetailPanel
                  instance={instance}
                  componentStatus={componentStatus.data}
                  componentStatusLoading={componentStatus.loading}
                  componentStatusError={componentStatus.error}
                  onSaveConnectivity={saveConnectivity}
                  savingConnectivity={savingHosts}
                  onRefresh={() => void checkConnectivity()}
                  probing={probing}
                  checkResult={checkResult}
                />
              )}
            </>
          )}
        </div>
        <footer className="cluster-detail-footer">
          <WorkspaceNote title={context.title}>{context.body}</WorkspaceNote>
        </footer>
      </div>
    </ClusterVersionShell>
  );
}
