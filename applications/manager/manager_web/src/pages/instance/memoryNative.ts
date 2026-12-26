import { dump, JSON_SCHEMA, load } from 'js-yaml';
import type { MemorySchema, MemorySpec } from '../../services/api';

export type Format = 'YAML' | 'JSON';
type Fields = MemorySchema['properties'];
type Config = Record<string, unknown>;

export function nativeConfig(spec: MemorySpec, fields: Fields): Config {
  // Offline snapshots can still be read as the original flat declarations.
  if (Object.keys(spec).some(key => !fields[key])) return spec;
  const root: Config = { memory_api: {} };
  for (const [key, value] of Object.entries(spec)) {
    const path = fields[key].native_path.split('.');
    const leaf = path.pop()!;
    let node = root;
    for (const part of path) node = (node[part] ??= {}) as Config;
    node[leaf] = value;
  }
  return root;
}

export function serialize(config: unknown, format: Format): string {
  return format === 'JSON' ? JSON.stringify(config, null, 2) : dump(config, { schema: JSON_SCHEMA, lineWidth: -1 });
}

export function readNative(text: string) {
  const doc = load(text, { schema: JSON_SCHEMA });
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) throw new Error();
  return doc;
}

// Mode changes are local. Inputs containing deployment settings, raw model
// connections or unknown paths must pass through the server's preview flow.
export function managedDraft(text: string, fields: Fields): MemorySpec {
  const names = new Map(Object.entries(fields).map(([key, field]) => [field.native_path, key]));
  const spec: MemorySpec = {};
  function visit(value: unknown, path: string) {
    const key = names.get(path);
    if (key) {
      const type = fields[key].type;
      const valid = type === 'array' ? Array.isArray(value) && value.every(v => typeof v === 'string')
        : type === 'integer' ? Number.isInteger(value) : typeof value === type;
      if (!valid) throw new Error();
      spec[key] = value as MemorySpec[string];
      return;
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error();
    const entries = Object.entries(value);
    if (!entries.length && path !== 'memory_api') throw new Error();
    for (const [name, child] of entries) {
      if (name.includes('.')) throw new Error();
      visit(child, path ? path + '.' + name : name);
    }
  }
  visit(readNative(text), '');
  return spec;
}

export function parsePayload(text: string, schema: MemorySchema): string {
  // Preserve values for the host's system-default comparisons. Strip credentials
  // and deployment subtrees locally, retaining their paths for confirmation.
  const deployment = new Set(schema.deployment_paths);
  function visit(value: unknown, path: string): unknown {
    if (deployment.has(path) || /(?:api[_-]?key|password|secret|token|authorization)$/i.test(path)) return null;
    if (typeof value === 'string' && path.endsWith('base_url') && /[@?#]/.test(value)) return null;
    if (typeof value === 'number' && !Number.isFinite(value)) throw new Error();
    if (Array.isArray(value)) return value.map(v => visit(v, path));
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, visit(v, path ? path + '.' + k : k)]));
    }
    return value;
  }
  return JSON.stringify(visit(readNative(text), ''));
}

export function downloadConfig(content: string, format: Format) {
  const anchor = document.createElement('a');
  anchor.href = URL.createObjectURL(new Blob([content], { type: format === 'YAML' ? 'application/yaml' : 'application/json' }));
  anchor.download = 'agent-memory-config.' + (format === 'YAML' ? 'yml' : 'json');
  anchor.click();
  URL.revokeObjectURL(anchor.href);
}
