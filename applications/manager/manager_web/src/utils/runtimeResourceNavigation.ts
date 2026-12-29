import { templateReturnPath } from './agentFlowContext';

type RuntimeCatalog = 'service-config-templates' | 'container-templates';

function localId(value: string | null | undefined): string | null {
  return value && /^[A-Za-z0-9_-]{1,128}$/.test(value) ? value : null;
}

/** Only allow the runtime template catalog as a return target. */
export function runtimeTemplateReturnPath(value: string | null): string {
  if (!value || !/^\/service-config-templates(?:\?|$)/.test(value) || /[\\\r\n]/.test(value)) {
    return '/service-config-templates';
  }
  const query = new URLSearchParams(value.includes('?') ? value.slice(value.indexOf('?') + 1) : '');
  query.delete('create');
  return `/service-config-templates${query.size ? `?${query}` : ''}`;
}

/** Keep an explicit cluster identity; never accept an arbitrary return URL. */
export function runtimePreparationCluster(params: URLSearchParams): string | null {
  return localId(params.get('cluster') || params.get('clusterId'));
}

function flowContext(params: URLSearchParams): URLSearchParams {
  const query = new URLSearchParams();
  const template = params.get('template') || params.get('templateId');
  if (template) query.set('template', template);
  if (params.get('setup') === '1') query.set('setup', '1');
  if (params.has('returnTo')) {
    const raw = params.get('returnTo');
    query.set(
      'returnTo',
      raw && raw.startsWith('/service-config-templates')
        ? runtimeTemplateReturnPath(raw)
        : templateReturnPath(raw),
    );
  }
  return query;
}

/** After saving a runtime binding, keep setup only for its original cluster. */
export function savedRuntimeBindingContext(params: URLSearchParams, instanceId: string): URLSearchParams {
  const context = new URLSearchParams();
  if (params.has('returnTo')) context.set('returnTo', runtimeTemplateReturnPath(params.get('returnTo')));
  if (runtimePreparationCluster(params) === instanceId && params.get('setup') === '1') {
    context.set('setup', '1');
  }
  return context;
}

/** Catalog hops carry preparation context, but never reopen a consumed create action. */
export function runtimeCatalogPath(catalog: RuntimeCatalog, params = new URLSearchParams(), instanceId?: string): string {
  const query = flowContext(params);
  const cluster = localId(instanceId) || runtimePreparationCluster(params);
  if (cluster) query.set('cluster', cluster);
  const prepared = localId(params.get('preparedRuntime'));
  if (cluster && prepared) query.set('preparedRuntime', prepared);
  return `/${catalog}${query.size ? `?${query}` : ''}`;
}

/** A selected catalog template only prefills the binding form; it never creates a binding. */
export function runtimeClusterReturnPath(params: URLSearchParams, templateId?: string): string | null {
  const cluster = runtimePreparationCluster(params);
  if (!cluster) return null;
  const query = flowContext(params);
  const selected = localId(templateId);
  if (selected) {
    query.set('create', '1');
    query.set('runtimeTemplate', selected);
  }
  return `/instances/${encodeURIComponent(cluster)}/service-resources${query.size ? `?${query}` : ''}`;
}
