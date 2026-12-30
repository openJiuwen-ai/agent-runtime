import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfigRefreshCostHint } from '../../components/ConfigRefreshCostHint';
import { JsonField, tryParseJson, useInvalidJsonChecker } from '../../components/JsonField';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { useFormDirty } from '../../hooks/useFormDirty';
import { ApiError, SkillSourceCatalogApi, SourceConfigTemplateApi } from '../../services/api';
import {
  findProvider,
  joinCapabilityList,
  parseCapabilityList,
  providersForKind,
  type SourceProviderOption,
} from '../../services/sourceProviderCatalog';
import { toast } from '../../stores/uiStore';
import type {
  SkillSourceProviderType,
  SourceConfigKind,
  SourceConfigTemplate,
  SourceConfigTemplateCreateBody,
  SourceConfigTemplateUpdateBody,
} from '../../types';
import { safeStringify } from '../../utils/format';
import { findUnsafeTextField } from '../../utils/safeText';

interface Props {
  open: boolean;
  template: SourceConfigTemplate | null;
  copyFrom?: SourceConfigTemplate;
  defaultKind?: SourceConfigKind;
  lockKind?: boolean;
  onClose: () => void;
  onSaved: (saved: SourceConfigTemplate) => void;
}

const FIELD_MAX_LENGTH = {
  template_name: 128,
  description: 512,
  display_name: 128,
  source_id: 128,
  provider_type: 128,
  endpoint_ref: 2048,
} as const;

const KIND_OPTIONS: SourceConfigKind[] = ['skill', 'connector', 'plugin'];

interface FormState {
  template_name: string;
  description: string;
  display_name: string;
  kind: SourceConfigKind;
  source_id: string;
  provider_type: string;
  endpoint_ref: string;
  capabilities: string;
  allowed_hosts: string;
  advanced: string;
}

const emptyAdvanced = '{\n  "enabled": true,\n  "priority": 100,\n  "verify_ssl": true,\n  "allow_insecure_http": false,\n  "options": {}\n}';

function applyProviderDefaults(
  base: FormState,
  provider: SourceProviderOption | undefined,
  force = false,
): FormState {
  if (!provider) return base;
  const knownIds = new Set(
    providersForKind(base.kind).map((p) => p.default_source_id),
  );
  const knownHostDefaults = new Set(
    providersForKind(base.kind).flatMap((p) => p.default_allowed_hosts),
  );
  const knownDisplayDefaults = new Set(
    providersForKind(base.kind)
      .map((p) => (p.default_display_name || '').trim())
      .filter(Boolean),
  );
  const currentHosts = parseCapabilityList(base.allowed_hosts);
  const fillSourceId = force || !base.source_id.trim() || knownIds.has(base.source_id.trim());
  const fillCaps = force || !base.capabilities.trim();
  const fillEndpoint = force || !base.endpoint_ref.trim();
  const fillDisplayName = force
    || !base.display_name.trim()
    || knownDisplayDefaults.has(base.display_name.trim());
  const fillHosts = force
    || currentHosts.length === 0
    || currentHosts.every((host) => knownHostDefaults.has(host));
  return {
    ...base,
    provider_type: provider.provider_type,
    source_id: fillSourceId ? provider.default_source_id : base.source_id,
    display_name: fillDisplayName
      ? (provider.default_display_name || provider.default_source_id || base.display_name)
      : base.display_name,
    capabilities: fillCaps ? joinCapabilityList(provider.capabilities) : base.capabilities,
    endpoint_ref: fillEndpoint
      ? (provider.default_endpoint_ref || base.endpoint_ref)
      : base.endpoint_ref,
    allowed_hosts: fillHosts
      ? joinCapabilityList(provider.default_allowed_hosts)
      : base.allowed_hosts,
  };
}

function skillProviderOptions(loaded: SkillSourceProviderType[]): SourceProviderOption[] {
  if (!loaded.length) return providersForKind('skill');
  return loaded.map((item) => findProvider('skill', item.provider_type) ?? {
    provider_type: item.provider_type,
    labelKey: '',
    default_source_id: item.default_source_id || item.provider_type,
    default_display_name: item.default_display_name || item.provider_type,
    default_endpoint_ref: item.default_endpoint_ref || '',
    // 留空时运行面使用扩展自身声明的能力
    capabilities: item.capabilities ?? [],
    default_allowed_hosts: item.default_allowed_hosts ?? [],
  });
}

/** 切换技能源类型：只替换空值或上一个类型的默认值，保留用户已填写的内容 */
function switchSkillProvider(
  base: FormState,
  nextType: string,
  options: SourceProviderOption[],
): FormState {
  const prevType = base.provider_type.trim();
  if (prevType === nextType) return base;
  const prev = options.find((p) => p.provider_type === prevType);
  const next = options.find((p) => p.provider_type === nextType);
  if (!next) return { ...base, provider_type: nextType };
  const pick = (current: string, before: string | undefined, after: string | undefined) => {
    const value = current.trim();
    return !value || value === (before || '').trim() ? (after || '') : current;
  };
  const sameList = (a: string, b: string[] | undefined) => {
    const left = parseCapabilityList(a);
    const right = b ?? [];
    return left.length === right.length && left.every((item) => right.includes(item));
  };
  const hosts = parseCapabilityList(base.allowed_hosts);
  return {
    ...base,
    provider_type: nextType,
    source_id: pick(base.source_id, prev?.default_source_id, next.default_source_id),
    display_name: pick(base.display_name, prev?.default_display_name, next.default_display_name),
    endpoint_ref: pick(base.endpoint_ref, prev?.default_endpoint_ref, next.default_endpoint_ref),
    capabilities: joinCapabilityList(next.capabilities),
    allowed_hosts: !hosts.length || sameList(base.allowed_hosts, prev?.default_allowed_hosts)
      ? joinCapabilityList(next.default_allowed_hosts)
      : base.allowed_hosts,
  };
}

function emptyForm(kind: SourceConfigKind): FormState {
  const providers = providersForKind(kind);
  const base: FormState = {
    template_name: '',
    description: '',
    display_name: '',
    kind,
    source_id: '',
    provider_type: '',
    endpoint_ref: '',
    capabilities: '',
    allowed_hosts: '',
    advanced: emptyAdvanced,
  };
  return applyProviderDefaults(base, providers[0], true);
}

function extractAllowedHosts(downloadPolicy: unknown): {
  hosts: string[];
  restPolicy: Record<string, unknown> | null;
} {
  if (!downloadPolicy || typeof downloadPolicy !== 'object' || Array.isArray(downloadPolicy)) {
    return { hosts: [], restPolicy: null };
  }
  const policy = { ...(downloadPolicy as Record<string, unknown>) };
  const rawHosts = policy.allowed_hosts;
  delete policy.allowed_hosts;
  const hosts = Array.isArray(rawHosts)
    ? rawHosts.map((item) => String(item || '').trim()).filter(Boolean)
    : [];
  return { hosts, restPolicy: Object.keys(policy).length ? policy : null };
}

function extractDisplayName(options: unknown): {
  displayName: string;
  restOptions: Record<string, unknown>;
} {
  if (!options || typeof options !== 'object' || Array.isArray(options)) {
    return { displayName: '', restOptions: {} };
  }
  const restOptions = { ...(options as Record<string, unknown>) };
  const displayName = String(restOptions.display_name || '').trim();
  delete restOptions.display_name;
  return { displayName, restOptions };
}

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required ? <span className="text-danger ml-0.5" aria-hidden>*</span> : null}
    </label>
  );
}

function parseCapabilities(raw: string): string[] {
  return parseCapabilityList(raw);
}

export function SourceConfigTemplateModal({
  open,
  template,
  copyFrom,
  defaultKind = 'connector',
  lockKind = false,
  onClose,
  onSaved,
}: Props) {
  const { t } = useTranslation();
  const checkJson = useInvalidJsonChecker();
  const { markClean, isDirty } = useFormDirty(open);
  const [form, setForm] = useState<FormState>(() => emptyForm(defaultKind));
  const [saving, setSaving] = useState(false);
  const [skillProviders, setSkillProviders] = useState<SkillSourceProviderType[] | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setSkillProviders(null);
    SkillSourceCatalogApi.providerTypes()
      .then((data) => { if (!cancelled) setSkillProviders(data.items ?? []); })
      .catch(() => { if (!cancelled) setSkillProviders([]); });
    return () => { cancelled = true; };
  }, [open]);

  const skillOptions = useMemo(() => skillProviderOptions(skillProviders ?? []), [skillProviders]);

  useEffect(() => {
    if (!open) return;
    const sourceTemplate = template ?? copyFrom ?? null;
    if (!sourceTemplate) {
      const next = emptyForm(defaultKind);
      setForm(next);
      markClean(next);
      return;
    }
    const entry = sourceTemplate.source_entry || {};
    const known = new Set([
      'source_id',
      'provider_type',
      'endpoint_ref',
      'capabilities',
      'enabled',
      'priority',
      'auth_ref',
      'verify_ssl',
      'allow_insecure_http',
      'download_policy',
      'options',
    ]);
    const advanced: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(entry)) {
      if (!known.has(key) || ['enabled', 'priority', 'auth_ref', 'verify_ssl', 'allow_insecure_http', 'download_policy', 'options'].includes(key)) {
        if (key !== 'source_id' && key !== 'provider_type' && key !== 'endpoint_ref' && key !== 'capabilities') {
          advanced[key] = value;
        }
      }
    }
    if (!('enabled' in advanced)) advanced.enabled = entry.enabled ?? true;
    if (!('priority' in advanced) && entry.priority != null) advanced.priority = entry.priority;
    if (!('verify_ssl' in advanced) && entry.verify_ssl != null) advanced.verify_ssl = entry.verify_ssl;
    if (!('allow_insecure_http' in advanced) && entry.allow_insecure_http != null) {
      advanced.allow_insecure_http = entry.allow_insecure_http;
    }
    if (!('allow_insecure_http' in advanced)) advanced.allow_insecure_http = false;
    const { hosts, restPolicy } = extractAllowedHosts(
      advanced.download_policy ?? entry.download_policy,
    );
    if (restPolicy) advanced.download_policy = restPolicy;
    else delete advanced.download_policy;
    if (!('options' in advanced) && entry.options != null) advanced.options = entry.options;
    if (!('auth_ref' in advanced) && entry.auth_ref != null) advanced.auth_ref = entry.auth_ref;
    const { displayName, restOptions } = extractDisplayName(advanced.options ?? entry.options);
    advanced.options = restOptions;
    const caps = Array.isArray(entry.capabilities)
      ? entry.capabilities.map(String).join(', ')
      : '';
    const kind = (sourceTemplate.kind as SourceConfigKind) || defaultKind;
    const providerType = String(entry.provider_type || '');
    const provider = findProvider(kind, providerType);
    const next: FormState = {
      template_name: sourceTemplate.template_name,
      description: sourceTemplate.description ?? '',
      display_name:
        displayName
        || provider?.default_display_name
        || String(entry.source_id || ''),
      kind,
      source_id: String(entry.source_id || ''),
      provider_type: providerType,
      endpoint_ref: String(entry.endpoint_ref || ''),
      capabilities: caps,
      allowed_hosts: joinCapabilityList(hosts),
      advanced: safeStringify(advanced, 2),
    };
    if (!template && copyFrom) {
      next.template_name = `${next.template_name.slice(0, 117)} - copy`;
      if (next.display_name) next.display_name = `${next.display_name.slice(0, 123)} copy`;
    }
    setForm(next);
    markClean(next);
  }, [open, template, copyFrom, defaultKind, markClean]);

  const providerOptions = useMemo(() => {
    const savedTemplate = template ?? copyFrom;
    const savedType = form.kind === 'skill' && savedTemplate?.kind === 'skill'
      ? String(savedTemplate.source_entry?.provider_type || '').trim()
      : '';
    const listed = form.kind !== 'skill'
      ? providersForKind(form.kind)
      : savedType && !skillOptions.some((p) => p.provider_type === savedType)
        ? [...skillOptions, { provider_type: savedType, labelKey: '', default_source_id: savedType, capabilities: [], default_allowed_hosts: [] }]
        : skillOptions;
    const current = form.provider_type.trim();
    if (current && !listed.some((p) => p.provider_type === current)) {
      return [
        ...listed,
        {
          provider_type: current,
          labelKey: '',
          default_source_id: current,
          capabilities: parseCapabilityList(form.capabilities),
          default_allowed_hosts: parseCapabilityList(form.allowed_hosts),
        } satisfies SourceProviderOption,
      ];
    }
    return listed;
  }, [form.kind, form.provider_type, form.capabilities, form.allowed_hosts, skillOptions, template, copyFrom]);

  const update = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((prev) => {
      if (key === 'kind') {
        const nextKind = value as SourceConfigKind;
        const next = { ...prev, kind: nextKind, provider_type: '' };
        return applyProviderDefaults(next, providersForKind(nextKind)[0], true);
      }
      if (key === 'provider_type' && prev.kind === 'skill') {
        const next = switchSkillProvider(prev, String(value), skillOptions);
        const savedTemplate = template ?? copyFrom;
        const entry = savedTemplate?.source_entry;
        if (next !== prev && savedTemplate?.kind === 'skill' && String(entry?.provider_type || '').trim() === next.provider_type) {
          return { ...next, capabilities: Array.isArray(entry?.capabilities) ? entry.capabilities.map(String).join(', ') : '' };
        }
        return next;
      }
      if (key === 'provider_type') {
        const provider = findProvider(prev.kind, String(value));
        return applyProviderDefaults({ ...prev, provider_type: String(value) }, provider, true);
      }
      return { ...prev, [key]: value };
    });

  const submit = async () => {
    if (!form.template_name.trim()) {
      toast('warn', t('sourceConfigTemplate.fieldRequired', { field: t('sourceConfigTemplate.templateName') }));
      return;
    }
    if (!form.source_id.trim() || !form.provider_type.trim()) {
      toast('warn', t('sourceConfigTemplate.sourceIdProviderRequired'));
      return;
    }
    if (!form.display_name.trim()) {
      toast('warn', t('sourceConfigTemplate.fieldRequired', { field: t('sourceConfigTemplate.displayName') }));
      return;
    }
    const allowedHosts = parseCapabilityList(form.allowed_hosts);
    if (!allowedHosts.length) {
      toast('warn', t('sourceConfigTemplate.allowedHostsRequired'));
      return;
    }
    const unsafe = findUnsafeTextField([
      { label: t('sourceConfigTemplate.templateName'), value: form.template_name },
      { label: t('sourceConfigTemplate.templateDescription'), value: form.description },
      { label: t('sourceConfigTemplate.displayName'), value: form.display_name },
      { label: t('sourceConfigTemplate.sourceId'), value: form.source_id },
      { label: t('sourceConfigTemplate.providerType'), value: form.provider_type },
      { label: t('sourceConfigTemplate.allowedHosts'), value: form.allowed_hosts },
    ]);
    if (unsafe) {
      toast('warn', t('sourceConfigTemplate.unsafeText', { field: unsafe }));
      return;
    }
    const advancedErr = checkJson(form.advanced);
    if (advancedErr) {
      toast('danger', advancedErr);
      return;
    }
    const advancedObj = form.advanced.trim()
      ? (tryParseJson(form.advanced, {}) as Record<string, unknown>)
      : {};
    if (advancedObj == null || typeof advancedObj !== 'object' || Array.isArray(advancedObj)) {
      toast('danger', t('sourceConfigTemplate.advancedInvalid'));
      return;
    }
    const existingPolicy =
      advancedObj.download_policy && typeof advancedObj.download_policy === 'object'
        && !Array.isArray(advancedObj.download_policy)
        ? { ...(advancedObj.download_policy as Record<string, unknown>) }
        : {};
    existingPolicy.allowed_hosts = allowedHosts;
    const options =
      advancedObj.options && typeof advancedObj.options === 'object'
      && !Array.isArray(advancedObj.options)
        ? { ...(advancedObj.options as Record<string, unknown>) }
        : {};
    const displayName = form.display_name.trim();
    if (displayName) options.display_name = displayName;
    else delete options.display_name;
    const source_entry: Record<string, unknown> = {
      ...advancedObj,
      source_id: form.source_id.trim(),
      provider_type: form.provider_type.trim(),
      download_policy: existingPolicy,
      options,
    };
    if (form.endpoint_ref.trim()) source_entry.endpoint_ref = form.endpoint_ref.trim();
    const caps = parseCapabilities(form.capabilities);
    if (caps.length) source_entry.capabilities = caps;

    const body: SourceConfigTemplateCreateBody | SourceConfigTemplateUpdateBody = {
      template_name: form.template_name.trim(),
      description: form.description.trim() || null,
      kind: form.kind,
      source_entry,
    };

    setSaving(true);
    try {
      const saved = template
        ? await SourceConfigTemplateApi.update(template.template_id, body)
        : await SourceConfigTemplateApi.create({ ...body, enabled: true } as SourceConfigTemplateCreateBody);
      toast('success', t('success.saved'));
      onSaved(saved);
    } catch (error) {
      const detail = error instanceof ApiError ? error.detail : (error as Error).message;
      const detailText = typeof detail === 'string' ? detail : JSON.stringify(detail);
      if (/plaza display name conflicts/i.test(detailText)) {
        const match = detailText.match(/display_name='((?:\\'|[^'])*)'/);
        toast(
          'danger',
          t('sourceConfigTemplate.displayNameConflict', {
            name: match?.[1] || form.display_name.trim() || form.source_id.trim(),
          }),
        );
      } else {
        toast('danger', t('errors.saveFailed', { detail: detailText }));
      }
    } finally {
      setSaving(false);
    }
  };

  const modalTitle = (() => {
    if (lockKind) {
      const key = template
        ? `sourceConfigTemplate.edit_${form.kind}`
        : `sourceConfigTemplate.new_${form.kind}`;
      return t(key, {
        defaultValue: template ? t('sourceConfigTemplate.edit') : t('sourceConfigTemplate.new'),
      });
    }
    return template ? t('sourceConfigTemplate.edit') : t('sourceConfigTemplate.new');
  })();

  return (
    <Modal
      open={open}
      title={modalTitle}
      onClose={onClose}
      dirty={isDirty(form)}
      size="lg"
      footer={
        <>
          <ModalCancelButton />
          <button className="btn primary" onClick={() => void submit()} disabled={saving}>
            {saving ? t('common.loading') : t('common.save')}
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <div className="md:col-span-2">
          <FieldLabel required>{t('sourceConfigTemplate.templateName')}</FieldLabel>
          <LimitedTextInput
            value={form.template_name}
            maxLength={FIELD_MAX_LENGTH.template_name}
            onChange={(value) => update('template_name', value)}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('sourceConfigTemplate.templateDescription')}</FieldLabel>
          <LimitedTextInput
            value={form.description}
            maxLength={FIELD_MAX_LENGTH.description}
            onChange={(value) => update('description', value)}
          />
        </div>
        {!lockKind ? (
          <div>
            <FieldLabel required>{t('sourceConfigTemplate.kind')}</FieldLabel>
            <select
              className="select"
              value={form.kind}
              onChange={(event) => update('kind', event.target.value as SourceConfigKind)}
            >
              {KIND_OPTIONS.map((kind) => (
                <option key={kind} value={kind}>
                  {t(`sourceConfigTemplate.kind_${kind}`)}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        <div>
          <FieldLabel required>{t('sourceConfigTemplate.sourceId')}</FieldLabel>
          <LimitedTextInput
            value={form.source_id}
            maxLength={FIELD_MAX_LENGTH.source_id}
            onChange={(value) => update('source_id', value)}
          />
        </div>
        <div>
          <FieldLabel required>{t('sourceConfigTemplate.providerType')}</FieldLabel>
          {providerOptions.length > 0 ? (
            <>
              <select
                className="select"
                value={form.provider_type}
                onChange={(event) => update('provider_type', event.target.value)}
              >
                {!form.provider_type ? (
                  <option value="">{t('sourceConfigTemplate.providerSelect')}</option>
                ) : null}
                {providerOptions.map((provider) => (
                  <option key={provider.provider_type} value={provider.provider_type}>
                    {provider.provider_type}
                  </option>
                ))}
              </select>
              <div className="mt-1 text-[11px] text-muted">
                {form.kind === 'skill' && form.provider_type && !findProvider('skill', form.provider_type)
                  ? t(!skillProviders?.length || skillOptions.some((p) => p.provider_type === form.provider_type.trim())
                    ? 'sourceConfigTemplate.providerSkillLoadedHint'
                    : 'sourceConfigTemplate.providerSkillMissingHint')
                  : form.provider_type
                  ? t(
                      findProvider(form.kind, form.provider_type)?.labelKey
                        || 'sourceConfigTemplate.providerHint',
                      { defaultValue: t('sourceConfigTemplate.providerHint') },
                    )
                  : t('sourceConfigTemplate.providerHint')}
              </div>
            </>
          ) : (
            <LimitedTextInput
              value={form.provider_type}
              maxLength={FIELD_MAX_LENGTH.provider_type}
              onChange={(value) => update('provider_type', value)}
            />
          )}
        </div>
        <div>
          <FieldLabel required>{t('sourceConfigTemplate.displayName')}</FieldLabel>
          <LimitedTextInput
            value={form.display_name}
            maxLength={FIELD_MAX_LENGTH.display_name}
            onChange={(value) => update('display_name', value)}
            placeholder={t('sourceConfigTemplate.displayNamePlaceholder')}
          />
        </div>
        <div>
          <FieldLabel>{t('sourceConfigTemplate.endpointRef')}</FieldLabel>
          <LimitedTextInput
            value={form.endpoint_ref}
            maxLength={FIELD_MAX_LENGTH.endpoint_ref}
            onChange={(value) => update('endpoint_ref', value)}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel required>{t('sourceConfigTemplate.allowedHosts')}</FieldLabel>
          <input
            className="input"
            value={form.allowed_hosts}
            onChange={(event) => update('allowed_hosts', event.target.value)}
            placeholder="swarmskills.openjiuwen.com, openjiuwen-market.obs.*.myhuaweicloud.com"
          />
          <div className="mt-1 text-[11px] text-muted">{t('sourceConfigTemplate.allowedHostsHint')}</div>
        </div>
        <div className="md:col-span-2">
          <JsonField
            label={t('sourceConfigTemplate.advanced')}
            hint={t('sourceConfigTemplate.advancedHint')}
            value={form.advanced}
            onChange={(value) => update('advanced', value)}
            rows={10}
          />
        </div>
        <div className="md:col-span-2">
          <ConfigRefreshCostHint />
        </div>
      </div>
    </Modal>
  );
}
