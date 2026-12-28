import {
  A2AAccessPolicyTemplateApi, AgentTemplateApi, ContainerTemplateApi, EmbeddingTemplateApi, ExtensionTemplateApi, ExpertPackageTemplateApi,
  InstanceAgentResourceApi, InstanceApi, InstanceServiceResourceApi, McpTemplateApi, ModelTemplateApi,
  ExecutionGuardTemplateApi, AdvancedConfigTemplateApi, A2uiTemplateApi, RecommendationTemplateApi, PermissionsTemplateApi, ReactTemplateApi, SkillPrebuiltTemplateApi, SourceConfigTemplateApi, type AgentTemplate,
} from './api';
import { collectPages } from '../utils/overview';
import { parseRefChain } from '../utils/templateRef';
import { ClusterConfigVersionApi } from './configVersionApi';

type CatalogResource = {
  template_name: string;
  enabled: boolean;
  kind?: string;
  highlights?: Array<{ label: string; value: string }>;
  snapshot?: Record<string, unknown>;
};

function modelHighlights(resource: {
  model_provider?: string;
  model_id?: string;
  model_type?: string | number;
  api_base?: string;
}): CatalogResource['highlights'] {
  return [
    { label: 'provider', value: resource.model_provider || '—' },
    { label: 'model_id', value: resource.model_id || '—' },
    ...(resource.model_type != null && resource.model_type !== ''
      ? [{ label: 'type', value: String(resource.model_type) }]
      : []),
  ];
}

function omitSecrets(data: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(data)) {
    if (/api_key|auth_headers|secret|password|token|kubeconfig/i.test(key)) continue;
    if (value === undefined) continue;
    out[key] = value;
  }
  return out;
}

function snapshotFrom(resource: Record<string, unknown>, extra?: Record<string, unknown>): Record<string, unknown> {
  const { id: _id, reference_count: _ref, created_at: _c, updated_at: _u, data: _d, ...rest } = resource;
  return omitSecrets({ ...rest, ...extra });
}

const catalogs: Record<string, { get: (id: string) => Promise<CatalogResource>; path?: string }> = {
  ...Object.fromEntries(['default_model', 'video_model', 'audio_model', 'vision_model', 'image_gen_model'].map(slot => [slot, {
    get: async (id: string) => {
      const resource = await ModelTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        highlights: modelHighlights({
          model_provider: resource.model_provider,
          model_id: resource.model_id,
          model_type: String(resource.model_type),
          api_base: resource.api_base,
        }),
        snapshot: snapshotFrom({
          ...resource,
          model_type: String(resource.model_type),
        } as unknown as Record<string, unknown>),
      };
    },
    path: '/model-templates',
  }])),
  embedding_model: {
    get: async (id) => {
      const resource = await EmbeddingTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        highlights: [
          { label: 'provider', value: resource.model_provider || '—' },
          { label: 'model_id', value: resource.model_id || '—' },
        ],
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/embedding-templates',
  },
  skill_prebuilt: {
    get: async (id) => {
      const resource = await SkillPrebuiltTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        highlights: [
          { label: 'skill_id', value: resource.skill_id || '—' },
          { label: 'version_id', value: resource.version_id || '—' },
        ],
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/skill-prebuilt-templates',
  },
  expert_package: {
    get: async (id) => {
      const resource = await ExpertPackageTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        highlights: [{ label: 'packages', value: String(resource.packages?.length ?? 0) }],
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/expert-package-templates',
  },
  extension_config: {
    get: async (id) => {
      const resource = await ExtensionTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/extension-config-templates',
  },
  mcp: {
    get: async (id) => {
      const resource = await McpTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        highlights: [
          { label: 'transport', value: String(resource.mcp_entry?.transport || '—') },
          { label: 'url', value: String(resource.mcp_entry?.url || '—') },
        ],
        snapshot: snapshotFrom({
          template_id: resource.template_id,
          template_name: resource.template_name,
          description: resource.description ?? null,
          enabled: resource.enabled,
          mcp_entry: {
            name: resource.mcp_entry?.name,
            transport: resource.mcp_entry?.transport,
            url: resource.mcp_entry?.url,
            timeout_s: resource.mcp_entry?.timeout_s ?? null,
          },
        }),
      };
    },
    path: '/mcp-templates',
  },
  source_config: {
    get: async (id) => {
      const resource = await SourceConfigTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        kind: resource.kind,
        highlights: [{ label: 'kind', value: String(resource.kind || '—') }],
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    // 与新建 Agent 一致：技能源落在技能合页的 sources tab
    path: '/skill-prebuilt-templates?tab=sources',
  },
  permissions: {
    get: async (id) => {
      const resource = await PermissionsTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/safety-guardrails',
  },
  execution_guard: {
    get: async (id) => {
      const resource = await ExecutionGuardTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/execution-guard-templates',
  },
  advanced_config: {
    get: async (id) => {
      const resource = await AdvancedConfigTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/advanced-config-templates',
  },
  a2ui: {
    get: async (id) => {
      const resource = await A2uiTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/a2ui-templates',
  },
  recommendation: {
    get: async (id) => {
      const resource = await RecommendationTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/recommendation-templates',
  },
  react: {
    get: async (id) => {
      const resource = await ReactTemplateApi.get(id);
      return {
        template_name: resource.template_name,
        enabled: resource.enabled,
        snapshot: snapshotFrom(resource as unknown as Record<string, unknown>),
      };
    },
    path: '/react-templates',
  },
  // A2A 管理页暂隐藏：仍解析策略名称，但不提供目录跳转
  a2a_access_policy: {
    get: async (id) => {
      const policy = await A2AAccessPolicyTemplateApi.get(id);
      return {
        template_name: policy.policy_name,
        enabled: policy.enabled,
        snapshot: omitSecrets({
          policy_id: id,
          policy_name: policy.policy_name,
          enabled: policy.enabled,
          ...(policy as unknown as Record<string, unknown>),
        }),
      };
    },
  },
};

export async function loadAgentReferences(agent: AgentTemplate) {
  const rows: Array<{
    slot: string;
    id: string;
    name: string;
    enabled: boolean;
    path?: string;
    error: string | null;
    dynamic: boolean;
    highlights?: Array<{ label: string; value: string }>;
    snapshot?: Record<string, unknown>;
  }> = [];
  // Sequential reads avoid flooding the API with large imported definitions.
  for (const [slot, refs] of Object.entries(agent.template_ref || {})) {
    for (const ref of refs) {
      for (const segment of parseRefChain(ref).segments) {
        if (segment.mode !== 'template') {
          rows.push({ slot, id: ref, name: ref, enabled: true, path: undefined, error: null, dynamic: true });
          continue;
        }
        const id = segment.templateId;
        if (!id) continue;
        const catalog = catalogs[slot];
        try {
          if (!catalog) throw new Error('Unsupported reference type');
          const resource = await catalog.get(id);
          const sourceKind = slot === 'source_config' ? resource.kind : undefined;
          const displaySlot = sourceKind === 'connector' ? 'connector_source' : slot;
          const path = sourceKind === 'connector'
            ? '/mcp-templates?tab=sources'
            : sourceKind === 'skill'
              ? '/skill-prebuilt-templates?tab=sources'
              : catalog.path;
          rows.push({
            slot: displaySlot,
            id,
            name: resource.template_name,
            enabled: resource.enabled,
            path,
            error: null,
            dynamic: false,
            highlights: resource.highlights,
            snapshot: resource.snapshot,
          });
        } catch (error) {
          rows.push({ slot, id, name: id, enabled: false, path: catalog?.path, error: (error as Error).message, dynamic: false });
        }
      }
    }
  }
  return rows;
}

/** 当前下发生效的集群配置版本；尚未下发或读取失败时为空。 */
async function loadClusterConfigVersion(clusterId: string): Promise<string | null> {
  try {
    const head = await ClusterConfigVersionApi.head(clusterId);
    const version = (head.effective_version || '').trim();
    return version || null;
  } catch {
    return null;
  }
}

export async function loadAgentBindings(templateId: string) {
  const instances = await collectPages((page, page_size) => InstanceApi.list({ page, page_size }));
  const results = [];
  for (const instance of instances) {
    try {
      const resources = await collectPages((page, page_size) => InstanceAgentResourceApi.listInstanceAgentResources(instance.cluster_id, { page, page_size }));
      const matched = resources.filter(r => r.ref_template_id === templateId);
      const clusterVersion = matched.length ? await loadClusterConfigVersion(instance.cluster_id) : null;
      results.push({ instance, resources: matched, error: null, clusterVersion });
    } catch (error) {
      results.push({
        instance,
        resources: [],
        error: (error as Error).message,
        clusterVersion: await loadClusterConfigVersion(instance.cluster_id),
      });
    }
  }
  return results;
}

/** 运行时模板关联的集群绑定（扫描各实例 service-resources）。 */
export async function loadServiceConfigBindings(templateId: string) {
  const instances = await collectPages((page, page_size) => InstanceApi.list({ page, page_size }));
  const results = [];
  for (const instance of instances) {
    try {
      const resources = await collectPages((page, page_size) =>
        InstanceServiceResourceApi.listInstanceResources(instance.cluster_id, { page, page_size }),
      );
      const matched = resources.filter((r) => r.ref_template_id === templateId);
      const clusterVersion = matched.length ? await loadClusterConfigVersion(instance.cluster_id) : null;
      results.push({
        instance,
        resources: matched,
        error: null as string | null,
        clusterVersion,
      });
    } catch (error) {
      results.push({
        instance,
        resources: [],
        error: (error as Error).message,
        clusterVersion: await loadClusterConfigVersion(instance.cluster_id),
      });
    }
  }
  return results;
}

/** Show the saved package reference carried by an Agent binding, never browser-local preview data. */
export async function loadAgentExpertPackages(templateId: string) {
  const agent = await AgentTemplateApi.get(templateId);
  return loadAgentReferences({ ...agent, template_ref: { expert_package: agent.template_ref?.expert_package ?? [] } });
}

/** 运行时模板发布时冻结容器模板详情。 */
export async function loadRuntimeContainers() {
  return collectPages((page, page_size) => ContainerTemplateApi.list({ page, page_size }));
}
