import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { ConfigRefreshCostHint } from '../../components/ConfigRefreshCostHint';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { useFormDirty } from '../../hooks/useFormDirty';
import {
  SkillPrebuiltTemplateApi,
  SkillSourceCatalogApi,
  SourceConfigTemplateApi,
  ApiError,
} from '../../services/api';
import { toast } from '../../stores/uiStore';
import { catalogSkillIntro } from '../../utils/catalogSkillIntro';
import { findUnsafeTextField } from '../../utils/safeText';
import { isValidHttpUrl } from '../../utils/url';
import type {
  SkillPrebuiltTemplate,
  SkillPrebuiltTemplateUpdateBody,
  SkillSourceCatalogItem,
} from '../../types';
import { LimitedTextInput } from '../../components/LimitedTextInput';

interface Props {
  open: boolean;
  template: SkillPrebuiltTemplate | null;
  copyFrom?: SkillPrebuiltTemplate;
  onClose: () => void;
  /** created=true 表示新建成功，便于父级展示「去 Agent 模板引用」引导 */
  /** batch 为批量新建时成功创建的全部模板 */
  onSaved: (saved: SkillPrebuiltTemplate & { created: boolean; batch?: SkillPrebuiltTemplate[] }) => void;
}

/** 与 skill_prebuilt_template 表 ColumnDefinition length 一致 */
const FIELD_MAX_LENGTH = {
  template_name: 128,
  description: 512,
  skill_id: 512,
  package_url: 2048,
  source_id: 64,
  version_id: 128,
} as const;

const BUILTIN_SOURCE_ID = 'swarmskillhub';

type InstallMode = 'spi' | 'url';
type SourceKind = 'builtin' | 'source' | 'used';

type SourceOption = {
  id: string;
  kind: SourceKind;
};

function clipField(value: string, max: number): string {
  return value.slice(0, max);
}

type CatalogPick = {
  item: SkillSourceCatalogItem;
  versionId: string;
};

type PendingSpiItem = {
  kind: 'spi';
  sourceId: string;
  item: SkillSourceCatalogItem;
  versionId: string;
};

type PendingUrlItem = {
  kind: 'url';
  skillId: string;
  description: string;
  packageUrl: string;
  sha256: string;
};

type PendingItem = PendingSpiItem | PendingUrlItem;

function pendingItemKey(item: PendingItem): string {
  return item.kind === 'spi'
    ? `spi:${item.sourceId}:${item.item.skill_id}`
    : `url:${item.skillId}`;
}


function defaultCatalogVersion(item: SkillSourceCatalogItem): string {
  return clipField(item.version_id || item.all_versions?.[0] || '', FIELD_MAX_LENGTH.version_id);
}

function catalogVersionOptions(item: SkillSourceCatalogItem, versionId: string): string[] {
  if (item.all_versions?.length) return item.all_versions;
  return versionId ? [versionId] : [];
}

function catalogSkillName(item: SkillSourceCatalogItem): string {
  return clipField(item.display_name || item.name || item.skill_id, FIELD_MAX_LENGTH.template_name);
}

function catalogSkillDescription(item: SkillSourceCatalogItem): string {
  return catalogSkillIntro(item.description, FIELD_MAX_LENGTH.description);
}

function CatalogLoadingHint({ label, overlay = false }: { label: string; overlay?: boolean }) {
  const content = (
    <div
      className="flex items-center gap-2 rounded-md border px-4 py-2.5 shadow-sm"
      style={{ background: 'var(--card)', borderColor: 'var(--primary)' }}
    >
      <svg
        className="h-4 w-4 shrink-0 animate-spin"
        style={{ color: 'var(--primary)' }}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={2}
        aria-hidden
      >
        <path strokeLinecap="round" d="M12 3a9 9 0 109 9" />
      </svg>
      <span className="text-sm font-medium text-text-strong">{label}</span>
    </div>
  );
  if (!overlay) {
    return (
      <div className="flex items-center justify-center py-12" role="status">
        {content}
      </div>
    );
  }
  return (
    <div
      className="absolute inset-0 z-10 flex items-center justify-center"
      style={{ background: 'var(--accent-subtle)' }}
      role="status"
    >
      {content}
    </div>
  );
}

async function loadPrebuiltSkillIds(sourceId: string): Promise<Set<string>> {
  const ids = new Set<string>();
  let page = 1;
  while (page <= 20) {
    const data = await SkillPrebuiltTemplateApi.list({
      page,
      page_size: 200,
      source_id: sourceId,
    });
    for (const row of data.items ?? []) {
      const skillId = (row.skill_id || '').trim();
      if (skillId) ids.add(skillId);
    }
    const total = data.total ?? data.items.length;
    if (!data.items.length || page * 200 >= total) break;
    page += 1;
  }
  return ids;
}

function catalogVersionText(
  item: SkillSourceCatalogItem,
  versionId: string,
  formatBoth: (version: string, versionId: string) => string,
): string {
  const version = (item.version || '').trim();
  if (version && versionId === item.version_id && version !== versionId) {
    return formatBoth(version, versionId);
  }
  return versionId;
}

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required && <span className="text-danger ml-0.5" aria-hidden="true">*</span>}
    </label>
  );
}

interface FormState {
  installMode: InstallMode;
  template_name: string;
  description: string;
  skill_id: string;
  package_url: string;
  source_id: string;
  version_id: string;
  sha256: string;
}

const empty: FormState = {
  installMode: 'spi',
  template_name: '',
  description: '',
  skill_id: '',
  package_url: '',
  source_id: '',
  version_id: '',
  sha256: '',
};

function resolveInstallMode(template: SkillPrebuiltTemplate | null): InstallMode {
  if (!template) return 'spi';
  return (template.source_id ?? '').trim() ? 'spi' : 'url';
}

function readDataString(data: Record<string, unknown> | null | undefined, key: string): string {
  if (!data || typeof data !== 'object') return '';
  const value = data[key];
  return typeof value === 'string' ? value : '';
}

function buildTemplateData(
  existing: Record<string, unknown> | null | undefined,
  sha256: string,
  provider: boolean,
  /** 未切换安装方式时保留另一侧历史 sha，避免静默删掉 */
  preserveInactiveSide = false,
): Record<string, unknown> | undefined {
  // 保留已有 data（含历史 author）；界面不再编辑 author
  const next: Record<string, unknown> = {
    ...(existing && typeof existing === 'object' ? { ...existing } : {}),
  };
  const sha = sha256.trim().toLowerCase();
  if (sha && !provider) {
    next.sha256 = sha;
  } else if (!(provider && preserveInactiveSide)) {
    delete next.sha256;
  }
  return Object.keys(next).length ? next : undefined;
}

function sourceIdFromEntry(entry: Record<string, unknown> | null | undefined): string {
  if (!entry) return '';
  const sid = entry.source_id;
  return typeof sid === 'string' ? sid.trim() : '';
}

function preferSourceKind(current: SourceKind | undefined, next: SourceKind): SourceKind {
  const rank: Record<SourceKind, number> = { builtin: 3, source: 2, used: 1 };
  if (!current) return next;
  return rank[next] > rank[current] ? next : current;
}

async function loadSkillSourceOptions(): Promise<SourceOption[]> {
  const kinds = new Map<string, SourceKind>([[BUILTIN_SOURCE_ID, 'builtin']]);
  try {
    const [skills, sources] = await Promise.all([
      SkillPrebuiltTemplateApi.list({ page: 1, page_size: 200 }),
      SourceConfigTemplateApi.list({
        page: 1,
        page_size: 200,
        enabled: true,
        kind: 'skill',
      }),
    ]);
    for (const row of sources.items ?? []) {
      const sid = sourceIdFromEntry(row.source_entry);
      if (!sid || sid === BUILTIN_SOURCE_ID) continue;
      kinds.set(sid, preferSourceKind(kinds.get(sid), 'source'));
    }
    for (const row of skills.items ?? []) {
      const sid = (row.source_id || '').trim();
      if (!sid || sid === BUILTIN_SOURCE_ID) continue;
      kinds.set(sid, preferSourceKind(kinds.get(sid), 'used'));
    }
  } catch {
    // 下拉仅作辅助；失败时仍保留内置源
  }
  return [...kinds.entries()]
    .map(([id, kind]) => ({ id, kind }))
    .sort((a, b) => {
      if (a.kind !== b.kind) {
        const rank: Record<SourceKind, number> = { builtin: 0, source: 1, used: 2 };
        return rank[a.kind] - rank[b.kind];
      }
      return a.id.localeCompare(b.id);
    });
}

function sourceOptionLabel(
  option: SourceOption,
  t: (key: string, opts?: Record<string, string>) => string,
): string {
  if (option.kind === 'builtin') {
    return t('skillWhitelistTemplate.sourceIdBuiltin', { id: option.id });
  }
  if (option.kind === 'source') {
    return t('skillWhitelistTemplate.sourceIdFromSkillSource', { id: option.id });
  }
  return t('skillWhitelistTemplate.sourceIdFromUsed', { id: option.id });
}

/** 可输入也可点选；列表经 portal 挂到 body，避免被 modal overflow 裁切 */
function SourceCombobox({
  value,
  options,
  maxLength,
  placeholder,
  ariaLabel,
  showIdDetails = false,
  onChange,
}: {
  value: string;
  options: SourceOption[];
  maxLength: number;
  placeholder: string;
  ariaLabel: string;
  showIdDetails?: boolean;
  onChange: (value: string) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({});
  const hostRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const filtered = useMemo(() => {
    const q = value.trim().toLowerCase();
    if (!q) return options;
    // 已精确选中某项时展示全量，便于切换到其他源
    if (options.some((opt) => opt.id.toLowerCase() === q)) return options;
    return options.filter((opt) => {
      const label = sourceOptionLabel(opt, t).toLowerCase();
      return opt.id.toLowerCase().includes(q) || label.includes(q);
    });
  }, [options, value, t]);

  useLayoutEffect(() => {
    if (!open || !hostRef.current) return;
    const sync = () => {
      const rect = hostRef.current?.getBoundingClientRect();
      if (!rect) return;
      const maxH = 192;
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const openUp = spaceBelow < Math.min(maxH, 120) && rect.top > spaceBelow;
      setMenuStyle({
        position: 'fixed',
        left: rect.left,
        width: Math.max(rect.width, 220),
        zIndex: 1100,
        maxHeight: Math.min(maxH, openUp ? rect.top - 8 : spaceBelow),
        ...(openUp
          ? { bottom: window.innerHeight - rect.top + 4 }
          : { top: rect.bottom + 4 }),
      });
    };
    sync();
    window.addEventListener('resize', sync);
    window.addEventListener('scroll', sync, true);
    return () => {
      window.removeEventListener('resize', sync);
      window.removeEventListener('scroll', sync, true);
    };
  }, [open, filtered.length]);

  // 点击菜单外（含 modal 其它区域）关闭；host 内由 useDismissWhenPointerLeaves 处理不够时兜底
  useEffect(() => {
    if (!open) return;
    const onDown = (event: PointerEvent) => {
      const path = event.composedPath();
      if (hostRef.current && path.includes(hostRef.current)) return;
      if (menuRef.current && path.includes(menuRef.current)) return;
      setOpen(false);
    };
    window.addEventListener('pointerdown', onDown, true);
    return () => window.removeEventListener('pointerdown', onDown, true);
  }, [open]);

  const menu =
    open && filtered.length > 0
      ? createPortal(
          <div
            ref={menuRef}
            className="dropdown-menu-surface overflow-y-auto"
            style={menuStyle}
            role="listbox"
            aria-label={ariaLabel}
          >
            {filtered.map((opt) => {
              const selected = opt.id === value.trim();
              return (
                <button
                  key={opt.id}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`dropdown-menu-option text-left${selected ? ' selected' : ''}`}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => {
                    onChange(opt.id);
                    setOpen(false);
                  }}
                >
                  {sourceOptionLabel(opt, t)}
                </button>
              );
            })}
          </div>,
          document.body,
        )
      : null;

  return (
    <div ref={hostRef}>
      <div className="skill-source-combobox">
        <input
          className="input skill-source-combobox__input"
          aria-label={ariaLabel}
          aria-expanded={open}
          aria-autocomplete="list"
          role="combobox"
          value={value}
          maxLength={maxLength}
          placeholder={placeholder}
          autoComplete="off"
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            onChange(e.target.value.slice(0, maxLength));
            setOpen(true);
          }}
        />
        <button
          type="button"
          className="skill-source-combobox__toggle"
          aria-label={t('skillWhitelistTemplate.sourceIdShowOptions')}
          aria-expanded={open}
          tabIndex={-1}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => setOpen((prev) => !prev)}
        >
          <svg className="h-3.5 w-3.5" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
            <path
              fillRule="evenodd"
              d="M5.22 7.22a.75.75 0 0 1 1.06 0L10 10.94l3.72-3.72a.75.75 0 1 1 1.06 1.06l-4.25 4.25a.75.75 0 0 1-1.06 0L5.22 8.28a.75.75 0 0 1 0-1.06Z"
              clipRule="evenodd"
            />
          </svg>
        </button>
        {showIdDetails && (
          <span
            className={`skill-source-combobox__count text-[11px] tabular-nums shrink-0 ${
              value.length >= maxLength ? 'text-danger' : 'text-muted'
            }`}
            aria-live="polite"
          >
            {value.length}/{maxLength}
          </span>
        )}
      </div>
      {menu}
      {showIdDetails && (
        <p className="text-xs text-muted mt-1">{t('skillWhitelistTemplate.sourceIdComboboxHint')}</p>
      )}
    </div>
  );
}

/** 编辑和复制沿用逐项填写的表单；新建走技能广场多选 */
export function SkillPrebuiltTemplateModal(props: Props) {
  if (props.template || props.copyFrom) {
    return <SkillPrebuiltTemplateEditModal {...props} />;
  }
  return <SkillPrebuiltTemplateCreateModal {...props} />;
}

function SkillPrebuiltTemplateEditModal({ open, template, copyFrom, onClose, onSaved }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const [form, setForm] = useState<FormState>(empty);
  const [saving, setSaving] = useState(false);
  const [sourceOptions, setSourceOptions] = useState<SourceOption[]>([
    { id: BUILTIN_SOURCE_ID, kind: 'builtin' },
  ]);
  /** 打开弹窗时按后端值推导的安装方式；仅当用户主动切换后才清空另一侧字段 */
  const initialInstallModeRef = useRef<InstallMode>('spi');

  useEffect(() => {
    if (!open) return;
    const sourceTemplate = template ?? copyFrom ?? null;
    const packageUrl = sourceTemplate?.package_url || '';
    const next: FormState = sourceTemplate
      ? {
          installMode: resolveInstallMode(sourceTemplate),
          template_name: clipField(sourceTemplate.template_name, FIELD_MAX_LENGTH.template_name),
          description: clipField(sourceTemplate.description ?? '', FIELD_MAX_LENGTH.description),
          skill_id: clipField(sourceTemplate.skill_id, FIELD_MAX_LENGTH.skill_id),
          package_url: clipField(packageUrl, FIELD_MAX_LENGTH.package_url),
          source_id: clipField(sourceTemplate.source_id ?? '', FIELD_MAX_LENGTH.source_id),
          version_id: clipField(sourceTemplate.version_id ?? '', FIELD_MAX_LENGTH.version_id),
          sha256: clipField(readDataString(sourceTemplate.data ?? undefined, 'sha256'), 64),
        }
      : {
          ...empty,
          source_id: BUILTIN_SOURCE_ID,
        };
    if (!template && copyFrom) next.template_name = `${next.template_name.slice(0, 117)} - copy`;
    initialInstallModeRef.current = next.installMode;
    setForm(next);
    markClean(next);

    let cancelled = false;
    void loadSkillSourceOptions().then((options) => {
      if (cancelled) return;
      // 只刷新选项；勿在 markClean 后再改 form，否则编辑 URL 模板会误判 dirty，
      // 也可能覆盖用户在请求返回前已输入的技能源 ID。新建分支的 next 已含内置源。
      setSourceOptions(options);
    });
    return () => {
      cancelled = true;
    };
  }, [open, template, copyFrom, markClean]);

  const update = <K extends keyof FormState>(k: K, v: FormState[K]) =>
    setForm((s) => ({ ...s, [k]: v }));

  const setInstallMode = (mode: InstallMode) => {
    setForm((s) => {
      if (mode !== 'spi' || s.source_id.trim()) {
        return { ...s, installMode: mode };
      }
      const fallback = sourceOptions[0]?.id ?? BUILTIN_SOURCE_ID;
      return { ...s, installMode: mode, source_id: fallback };
    });
  };

  const submit = async () => {
    if (!form.template_name.trim()) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.templateName') }));
      return;
    }
    if (!form.skill_id.trim()) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.skillId') }));
      return;
    }

    const provider = form.installMode === 'spi';
    const modeSwitched = Boolean(template ?? copyFrom) && form.installMode !== initialInstallModeRef.current;
    const sourceId = form.source_id.trim();
    const versionId = form.version_id.trim();
    const packageUrl = form.package_url.trim();

    if (provider) {
      if (!sourceId) {
        toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.sourceId') }));
        return;
      }
      if (!versionId) {
        toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.versionId') }));
        return;
      }
    } else {
      if (!packageUrl) {
        toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.packageUrl') }));
        return;
      }
      if (!isValidHttpUrl(packageUrl)) {
        toast('warn', t('skillWhitelistTemplate.skillSourceInvalid'));
        return;
      }
    }

    const unsafeChecks = [
      { label: t('skillWhitelistTemplate.templateName'), value: form.template_name },
      { label: t('skillWhitelistTemplate.templateDescription'), value: form.description },
      { label: t('skillWhitelistTemplate.skillId'), value: form.skill_id },
    ];
    if (provider) {
      unsafeChecks.push(
        { label: t('skillWhitelistTemplate.sourceId'), value: form.source_id },
        { label: t('skillWhitelistTemplate.versionId'), value: form.version_id },
      );
    }
    const unsafeField = findUnsafeTextField(unsafeChecks);
    if (unsafeField) {
      toast('warn', t('skillWhitelistTemplate.unsafeText', { field: unsafeField }));
      return;
    }

    const sha = provider ? '' : form.sha256.trim().toLowerCase();
    if (sha && !/^[0-9a-f]{64}$/.test(sha)) {
      toast('warn', t('skillWhitelistTemplate.sha256Invalid'));
      return;
    }

    const description = form.description.trim() || null;
    // 未切换安装方式时保留另一侧历史字段（含 data.sha256），避免双字段旧数据被静默清掉
    const data = buildTemplateData(
      (template ?? copyFrom)?.data ?? undefined,
      sha,
      provider,
      Boolean(template ?? copyFrom) && !modeSwitched,
    );
    const created = !template;

    setSaving(true);
    try {
      let saved: SkillPrebuiltTemplate;
      if (template) {
        const patch: SkillPrebuiltTemplateUpdateBody = {
          template_name: form.template_name.trim(),
          description,
          skill_id: form.skill_id.trim(),
          data: data ?? null,
        };
        if (provider) {
          patch.source_id = sourceId;
          patch.version_id = versionId;
          // 仅用户主动切到技能源时才清 URL；未切换则省略，保留历史 package_url
          if (modeSwitched && template.package_url) {
            patch.package_url = null;
          }
        } else {
          patch.package_url = packageUrl;
          // 仅用户主动切到技能包时才清 SPI 字段
          if (modeSwitched) {
            patch.source_id = '';
            patch.version_id = '';
          }
        }
        saved = await SkillPrebuiltTemplateApi.update(template.template_id, patch);
        toast('success', t('success.saved'));
      } else {
        saved = await SkillPrebuiltTemplateApi.create({
          template_name: form.template_name.trim(),
          description,
          skill_id: form.skill_id.trim(),
          package_url: provider ? !modeSwitched ? copyFrom?.package_url ?? undefined : undefined : packageUrl || undefined,
          source_id: provider ? sourceId || undefined : !modeSwitched ? copyFrom?.source_id ?? undefined : undefined,
          version_id: provider ? versionId || undefined : !modeSwitched ? copyFrom?.version_id ?? undefined : undefined,
          enabled: true,
          data,
        });
        toast('success', t('skillWhitelistTemplate.savedNeedBind'));
      }
      onSaved({ ...saved, created });
    } catch (e) {
      toast('danger', t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }));
    } finally {
      setSaving(false);
    }
  };

  const isSpi = form.installMode === 'spi';

  return (
    <Modal
      open={open}
      title={template ? t('skillWhitelistTemplate.edit') : t('skillWhitelistTemplate.new')}
      onClose={onClose}
      dirty={isDirty(form)}
      size="lg"
      footer={
        <>
          <ModalCancelButton />
          <button className="btn primary" onClick={submit} disabled={saving}>
            {saving ? t('common.loading') : t('common.save')}
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="md:col-span-2">
          <FieldLabel required>{t('skillWhitelistTemplate.templateName')}</FieldLabel>
          <LimitedTextInput
            value={form.template_name}
            maxLength={FIELD_MAX_LENGTH.template_name}
            onChange={(v) => update('template_name', v)}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('skillWhitelistTemplate.templateDescription')}</FieldLabel>
          <LimitedTextInput
            value={form.description}
            maxLength={FIELD_MAX_LENGTH.description}
            onChange={(v) => update('description', v)}
          />
        </div>

        <hr className="md:col-span-2 my-1 border-border" />
        {template ? (
          <dl className="md:col-span-2 grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-2 rounded-lg border border-border bg-bg-accent/30 px-3 py-2.5 text-sm">
            <dt className="text-muted">{t('skillWhitelistTemplate.installMode')}</dt>
            <dd className="flex flex-wrap items-center gap-2 min-w-0">
              <span className="tag">
                {isSpi ? t('skillWhitelistTemplate.modeSpiLabel') : t('skillWhitelistTemplate.modeUrlLabel')}
              </span>
              {isSpi && <span className="mono text-xs text-text-strong break-all">{form.source_id}</span>}
            </dd>
            <dt className="text-muted">{t('skillWhitelistTemplate.skillId')}</dt>
            <dd className="mono text-xs text-text-strong break-all">{form.skill_id}</dd>
          </dl>
        ) : (
          <>
            <div className="md:col-span-2">
              <FieldLabel required>{t('skillWhitelistTemplate.installMode')}</FieldLabel>
              <div className="flex gap-2" role="radiogroup" aria-label={t('skillWhitelistTemplate.installMode')}>
                <button
                  type="button"
                  role="radio"
                  aria-checked={isSpi}
                  className={`btn sm ${isSpi ? 'primary' : 'ghost'}`}
                  onClick={() => setInstallMode('spi')}
                >
                  {t('skillWhitelistTemplate.modeSpiLabel')}
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={!isSpi}
                  className={`btn sm ${!isSpi ? 'primary' : 'ghost'}`}
                  onClick={() => setInstallMode('url')}
                >
                  {t('skillWhitelistTemplate.modeUrlLabel')}
                </button>
              </div>
              <p className="text-xs text-muted mt-1">
                {isSpi ? t('skillWhitelistTemplate.modeSpiHint') : t('skillWhitelistTemplate.modeUrlHint')}
              </p>
            </div>

            <div className="md:col-span-2">
              <FieldLabel required>{t('skillWhitelistTemplate.skillId')}</FieldLabel>
              <LimitedTextInput
                value={form.skill_id}
                maxLength={FIELD_MAX_LENGTH.skill_id}
                onChange={(v) => update('skill_id', v)}
                placeholder={
                  isSpi
                    ? t('skillWhitelistTemplate.skillIdHintSpi')
                    : t('skillWhitelistTemplate.skillIdHintUrl')
                }
              />
            </div>

            {isSpi && (
              <div>
                <FieldLabel required>{t('skillWhitelistTemplate.sourceId')}</FieldLabel>
                <SourceCombobox
                  ariaLabel={t('skillWhitelistTemplate.sourceId')}
                  showIdDetails
                  value={form.source_id}
                  options={sourceOptions}
                  maxLength={FIELD_MAX_LENGTH.source_id}
                  placeholder={t('skillWhitelistTemplate.sourceIdHint')}
                  onChange={(v) => update('source_id', v)}
                />
              </div>
            )}
          </>
        )}

        {isSpi ? (
          <div className={template ? 'md:col-span-2' : undefined}>
            <FieldLabel required>{t('skillWhitelistTemplate.versionId')}</FieldLabel>
            <LimitedTextInput
              value={form.version_id}
              maxLength={FIELD_MAX_LENGTH.version_id}
              onChange={(v) => update('version_id', v)}
              placeholder={t('skillWhitelistTemplate.versionIdHint')}
            />
          </div>
        ) : (
          <>
            <div className="md:col-span-2">
              <FieldLabel required>{t('skillWhitelistTemplate.packageUrl')}</FieldLabel>
              <LimitedTextInput
                value={form.package_url}
                maxLength={FIELD_MAX_LENGTH.package_url}
                onChange={(v) => update('package_url', v)}
                placeholder={t('skillWhitelistTemplate.packageUrlHint')}
              />
            </div>
            <div className="md:col-span-2">
              <FieldLabel>{t('skillWhitelistTemplate.sha256')}</FieldLabel>
              <LimitedTextInput
                value={form.sha256}
                maxLength={64}
                onChange={(v) => update('sha256', v)}
                placeholder={t('skillWhitelistTemplate.sha256Hint')}
              />
            </div>
          </>
        )}
      </div>
      {template && <ConfigRefreshCostHint scope="template" />}
    </Modal>
  );
}

function SkillPrebuiltTemplateCreateModal({ open, onClose, onSaved }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const [form, setForm] = useState<FormState>(empty);
  const [saving, setSaving] = useState(false);
  const [sourceOptions, setSourceOptions] = useState<SourceOption[]>([
    { id: BUILTIN_SOURCE_ID, kind: 'builtin' },
  ]);
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [pickerPicks, setPickerPicks] = useState<CatalogPick[]>([]);
  const [pendingItems, setPendingItems] = useState<PendingItem[]>([]);
  const [catalogQuery, setCatalogQuery] = useState('');
  const [catalogQueryApplied, setCatalogQueryApplied] = useState('');
  const [catalogPage, setCatalogPage] = useState(1);
  const [prebuiltSkillIds, setPrebuiltSkillIds] = useState<Set<string>>(new Set());
  const [catalogItems, setCatalogItems] = useState<SkillSourceCatalogItem[]>([]);
  const [catalogError, setCatalogError] = useState('');
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogNextPage, setCatalogNextPage] = useState<number | null>(null);
  const [catalogTotal, setCatalogTotal] = useState<number | null>(null);
  const [catalogReloadKey, setCatalogReloadKey] = useState(0);
  const [manualFillVisible, setManualFillVisible] = useState(false);
  const [manualFillOpen, setManualFillOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const next: FormState = { ...empty, source_id: BUILTIN_SOURCE_ID };
    setForm(next);
    setCatalogOpen(false);
    setPickerPicks([]);
    setPendingItems([]);
    setCatalogQuery('');
    setCatalogQueryApplied('');
    setCatalogPage(1);
    setCatalogItems([]);
    setCatalogError('');
    setCatalogReloadKey(0);
    setManualFillVisible(false);
    setManualFillOpen(false);
    setPrebuiltSkillIds(new Set());
    markClean({ form: next, pendingItems: [] });

    let cancelled = false;
    void loadSkillSourceOptions().then((options) => {
      if (cancelled) return;
      // 只刷新选项；勿在 markClean 后再改 form，避免误判 dirty 或覆盖用户已输入的技能源 ID。
      setSourceOptions(options);
    });
    return () => {
      cancelled = true;
    };
  }, [open, markClean]);

  const update = <K extends keyof FormState>(k: K, v: FormState[K]) =>
    setForm((s) => ({ ...s, [k]: v }));

  const setInstallMode = (mode: InstallMode) => {
    setPickerPicks([]);
    setForm((s) => {
      if (mode !== 'spi' || s.source_id.trim()) {
        return { ...s, installMode: mode };
      }
      const fallback = sourceOptions[0]?.id ?? BUILTIN_SOURCE_ID;
      return { ...s, installMode: mode, source_id: fallback };
    });
  };

  useEffect(() => {
    if (!open || !catalogOpen || form.installMode !== 'spi') {
      setCatalogLoading(false);
      return;
    }
    const sourceId = form.source_id.trim();
    if (!sourceId) {
      setCatalogItems([]);
      setCatalogError('');
      setCatalogTotal(null);
      setCatalogLoading(false);
      return;
    }
    let cancelled = false;
    setCatalogLoading(true);
    void SkillSourceCatalogApi.catalog({
      source_id: sourceId,
      q: catalogQueryApplied || undefined,
      page: catalogPage,
      page_size: 20,
    }).then((data) => {
      if (cancelled) return;
      const items = data.items ?? [];
      setCatalogItems(items);
      setCatalogError(data.error ?? '');
      setCatalogNextPage(data.next_page ?? null);
      setCatalogTotal(typeof data.total === 'number' ? data.total : null);
      setPickerPicks((prev) => prev.map((pick) => {
        const matched = items.find((item) => item.skill_id === pick.item.skill_id);
        return matched ? { ...pick, item: matched } : pick;
      }));
    }).catch(() => {
      if (cancelled) return;
      setCatalogItems([]);
      setCatalogNextPage(null);
      setCatalogTotal(null);
      setCatalogError('unavailable');
    }).finally(() => {
      if (!cancelled) setCatalogLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [open, catalogOpen, form.installMode, form.source_id, catalogQueryApplied, catalogPage, catalogReloadKey]);

  useEffect(() => {
    const next = catalogQuery.trim();
    if (next === catalogQueryApplied) return;
    if (!next) {
      setCatalogQueryApplied('');
      setCatalogPage(1);
      return;
    }
    const timer = window.setTimeout(() => {
      setCatalogQueryApplied(next);
      setCatalogPage(1);
    }, 400);
    return () => window.clearTimeout(timer);
  }, [catalogQuery, catalogQueryApplied]);

  useEffect(() => {
    if (!open || form.installMode !== 'spi') {
      setPrebuiltSkillIds(new Set());
      return;
    }
    const sourceId = form.source_id.trim();
    if (!sourceId) {
      setPrebuiltSkillIds(new Set());
      return;
    }
    let cancelled = false;
    void loadPrebuiltSkillIds(sourceId).then((ids) => {
      if (!cancelled) setPrebuiltSkillIds(ids);
    }).catch(() => {
      if (!cancelled) setPrebuiltSkillIds(new Set());
    });
    return () => {
      cancelled = true;
    };
  }, [open, form.installMode, form.source_id]);

  const openCatalogPicker = () => {
    if (!form.source_id.trim()) return;
    const sourceId = form.source_id.trim();
    setPickerPicks(
      pendingItems
        .filter((item): item is PendingSpiItem => item.kind === 'spi' && item.sourceId === sourceId)
        .map((item) => ({ item: item.item, versionId: item.versionId })),
    );
    setCatalogQuery('');
    setCatalogQueryApplied('');
    setCatalogPage(1);
    setCatalogItems([]);
    setCatalogError('');
    setCatalogNextPage(null);
    setCatalogTotal(null);
    setCatalogReloadKey(0);
    setCatalogOpen(true);
  };

  const isSkillAlreadyPrebuilt = (skillId: string) => prebuiltSkillIds.has(skillId.trim());

  const toggleCatalogPick = (item: SkillSourceCatalogItem) => {
    if (isSkillAlreadyPrebuilt(item.skill_id)) return;
    setPickerPicks((prev) => {
      const exists = prev.some((pick) => pick.item.skill_id === item.skill_id);
      if (exists) return prev.filter((pick) => pick.item.skill_id !== item.skill_id);
      return [...prev, { item, versionId: defaultCatalogVersion(item) }];
    });
  };

  const updatePickerVersion = (skillId: string, versionId: string) => {
    setPickerPicks((prev) => prev.map((pick) => (
      pick.item.skill_id === skillId ? { ...pick, versionId } : pick
    )));
  };

  const confirmCatalogPicker = () => {
    if (pickerPicks.length === 0 || pickerPicks.some((pick) => !pick.versionId.trim())) return;
    if (pickerPicks.some((pick) => isSkillAlreadyPrebuilt(pick.item.skill_id))) {
      toast('warn', t('skillWhitelistTemplate.catalogAlreadyPrebuilt'));
      return;
    }
    const sourceId = form.source_id.trim();
    setPendingItems((prev) => [
      ...prev.filter((item) => !(item.kind === 'spi' && item.sourceId === sourceId)),
      ...pickerPicks.map((pick) => ({
        kind: 'spi' as const,
        sourceId,
        item: pick.item,
        versionId: pick.versionId,
      })),
    ]);
    setCatalogOpen(false);
  };

  useEffect(() => {
    if (!catalogOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      setCatalogOpen(false);
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [catalogOpen]);

  const addPendingItem = (item: PendingItem) => {
    const key = pendingItemKey(item);
    if (pendingItems.some((entry) => pendingItemKey(entry) === key)) {
      toast('warn', t('skillWhitelistTemplate.pendingDuplicate'));
      return false;
    }
    setPendingItems((prev) => [...prev, item]);
    return true;
  };

  const addManualSpiPending = () => {
    const sourceId = form.source_id.trim();
    const skillId = form.skill_id.trim();
    const versionId = form.version_id.trim();
    if (!sourceId) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.sourceSelect') }));
      return;
    }
    if (!skillId) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.skillId') }));
      return;
    }
    if (!versionId) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.versionId') }));
      return;
    }
    if (isSkillAlreadyPrebuilt(skillId)) {
      toast('warn', t('skillWhitelistTemplate.catalogAlreadyPrebuilt'));
      return;
    }
    if (!addPendingItem({
      kind: 'spi',
      sourceId,
      versionId,
      item: {
        skill_id: skillId,
        version_id: versionId,
        name: skillId,
        display_name: skillId,
      },
    })) return;
    setForm((prev) => ({ ...prev, skill_id: '', version_id: '' }));
  };

  const addUrlPending = () => {
    const skillId = form.skill_id.trim();
    const packageUrl = form.package_url.trim();
    const sha256 = form.sha256.trim().toLowerCase();
    if (!skillId) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.skillId') }));
      return;
    }
    if (!packageUrl) {
      toast('warn', t('skillWhitelistTemplate.fieldRequired', { field: t('skillWhitelistTemplate.packageUrl') }));
      return;
    }
    if (!isValidHttpUrl(packageUrl)) {
      toast('warn', t('skillWhitelistTemplate.skillSourceInvalid'));
      return;
    }
    if (sha256 && !/^[0-9a-f]{64}$/.test(sha256)) {
      toast('warn', t('skillWhitelistTemplate.sha256Invalid'));
      return;
    }
    const description = form.description.trim();
    if (!addPendingItem({ kind: 'url', skillId, description, packageUrl, sha256 })) return;
    setForm((prev) => ({ ...prev, skill_id: '', description: '', package_url: '', sha256: '' }));
  };

  const submit = async () => {
    if (pendingItems.length === 0) {
      toast('warn', t('skillWhitelistTemplate.pendingNeedItems'));
      return;
    }
    if (pendingItems.some((item) => item.kind === 'spi' && !item.versionId.trim())) {
      toast('warn', t('skillWhitelistTemplate.catalogNeedVersion'));
      return;
    }
    const unsafeChecks = pendingItems.flatMap((item) => (
      item.kind === 'spi'
        ? [
            { label: t('skillWhitelistTemplate.templateName'), value: catalogSkillName(item.item) },
            { label: t('skillWhitelistTemplate.templateDescription'), value: catalogSkillDescription(item.item) },
            { label: t('skillWhitelistTemplate.skillId'), value: item.item.skill_id },
            { label: t('skillWhitelistTemplate.sourceId'), value: item.sourceId },
            { label: t('skillWhitelistTemplate.versionId'), value: item.versionId },
          ]
        : [
            { label: t('skillWhitelistTemplate.templateName'), value: item.skillId },
            { label: t('skillWhitelistTemplate.templateDescription'), value: item.description },
            { label: t('skillWhitelistTemplate.skillId'), value: item.skillId },
            { label: t('skillWhitelistTemplate.packageUrl'), value: item.packageUrl },
          ]
    ));
    const unsafeField = findUnsafeTextField(unsafeChecks);
    if (unsafeField) {
      toast('warn', t('skillWhitelistTemplate.unsafeText', { field: unsafeField }));
      return;
    }
    const spiSources = [...new Set(pendingItems.filter((item): item is PendingSpiItem => item.kind === 'spi').map((item) => item.sourceId))];
    const prebuiltBySource = new Map<string, Set<string>>();
    for (const sourceId of spiSources) {
      prebuiltBySource.set(sourceId, await loadPrebuiltSkillIds(sourceId));
    }
    if (pendingItems.some((item) => (
      item.kind === 'spi' && prebuiltBySource.get(item.sourceId)?.has(item.item.skill_id.trim())
    ))) {
      toast('warn', t('skillWhitelistTemplate.catalogAlreadyPrebuilt'));
      return;
    }

    setSaving(true);
    try {
      let lastSaved: SkillPrebuiltTemplate | null = null;
      const batch: SkillPrebuiltTemplate[] = [];
      let createdCount = 0;
      for (const item of pendingItems) {
        try {
          lastSaved = item.kind === 'spi'
            ? await SkillPrebuiltTemplateApi.create({
                template_name: catalogSkillName(item.item),
                description: catalogSkillDescription(item.item) || null,
                skill_id: item.item.skill_id.trim(),
                source_id: item.sourceId,
                version_id: item.versionId.trim(),
                enabled: true,
              })
            : await SkillPrebuiltTemplateApi.create({
                template_name: clipField(item.skillId, FIELD_MAX_LENGTH.template_name),
                description: item.description || null,
                skill_id: item.skillId,
                package_url: item.packageUrl,
                enabled: true,
                data: buildTemplateData(undefined, item.sha256, false),
              });
          batch.push(lastSaved);
          createdCount += 1;
        } catch (e) {
          const detail = e instanceof ApiError ? e.detail : (e as Error).message;
          toast(
            createdCount > 0 ? 'warn' : 'danger',
            t('skillWhitelistTemplate.catalogBatchPartial', {
              ok: String(createdCount),
              fail: String(pendingItems.length - createdCount),
              detail,
            }),
          );
          if (lastSaved) onSaved({ ...lastSaved, created: true, batch });
          return;
        }
      }
      if (!lastSaved) return;
      toast(
        'success',
        createdCount > 1
          ? t('skillWhitelistTemplate.catalogBatchSaved', { count: String(createdCount) })
          : t('skillWhitelistTemplate.savedNeedBind'),
      );
      onSaved({ ...lastSaved, created: true, batch });
    } catch (e) {
      toast('danger', t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }));
    } finally {
      setSaving(false);
    }
  };

  const isSpi = form.installMode === 'spi';
  const catalogBusy = catalogLoading || catalogQuery.trim() !== catalogQueryApplied;
  const catalogFailed = Boolean(catalogError);

  return (
    <Modal
      open={open}
      title={t('skillWhitelistTemplate.new')}
      onClose={onClose}
      dirty={isDirty({ form, pendingItems })}
      size="lg"
      footer={
        <>
          <ModalCancelButton />
          <button
            className="btn primary"
            onClick={submit}
            disabled={saving || pendingItems.length === 0}
          >
            {saving ? t('common.loading') : t('common.save')}
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="md:col-span-2">
          <FieldLabel required>{t('skillWhitelistTemplate.installMode')}</FieldLabel>
          <div className="flex gap-2" role="radiogroup" aria-label={t('skillWhitelistTemplate.installMode')}>
            <button
              type="button"
              role="radio"
              aria-checked={isSpi}
              className={`btn sm ${isSpi ? 'primary' : 'ghost'}`}
              onClick={() => setInstallMode('spi')}
            >
              {t('skillWhitelistTemplate.modeSpiLabel')}
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={!isSpi}
              className={`btn sm ${!isSpi ? 'primary' : 'ghost'}`}
              onClick={() => setInstallMode('url')}
            >
              {t('skillWhitelistTemplate.modeUrlLabel')}
            </button>
          </div>
          <p className="text-xs text-muted mt-1">
            {isSpi ? t('skillWhitelistTemplate.modeSpiCreateHint') : t('skillWhitelistTemplate.modeUrlHint')}
          </p>
        </div>

        {!isSpi && (
        <div className="md:col-span-2">
          <FieldLabel required>{t('skillWhitelistTemplate.skillId')}</FieldLabel>
          <LimitedTextInput
            value={form.skill_id}
            maxLength={FIELD_MAX_LENGTH.skill_id}
            onChange={(v) => update('skill_id', v)}
            placeholder={t('skillWhitelistTemplate.skillIdHintUrl')}
          />
        </div>
        )}
        {!isSpi && (
          <div className="md:col-span-2">
            <FieldLabel>{t('skillWhitelistTemplate.templateDescriptionOptional')}</FieldLabel>
            <LimitedTextInput
              value={form.description}
              maxLength={FIELD_MAX_LENGTH.description}
              onChange={(v) => update('description', v)}
              placeholder={t('skillWhitelistTemplate.templateDescriptionHint')}
            />
          </div>
        )}

        {isSpi ? (
          <>
            <div className="md:col-span-2">
              <FieldLabel required>{t('skillWhitelistTemplate.sourceSelect')}</FieldLabel>
              <SourceCombobox
                ariaLabel={t('skillWhitelistTemplate.sourceSelect')}
                value={form.source_id}
                options={sourceOptions}
                maxLength={FIELD_MAX_LENGTH.source_id}
                placeholder={t('skillWhitelistTemplate.sourceSelectHint')}
                onChange={(v) => {
                  setForm((s) => (
                    s.source_id === v
                      ? s
                      : { ...s, source_id: v, skill_id: '', version_id: '' }
                  ));
                  setCatalogPage(1);
                  setPickerPicks([]);
                  setManualFillVisible(false);
                  setManualFillOpen(false);
                }}
              />
            </div>
            <div className="md:col-span-2 space-y-3">
              <button
                type="button"
                className="btn primary sm"
                disabled={!form.source_id.trim()}
                onClick={openCatalogPicker}
              >
                {pendingItems.some((item) => item.kind === 'spi' && item.sourceId === form.source_id.trim())
                  ? t('skillWhitelistTemplate.catalogRepick')
                  : t('skillWhitelistTemplate.catalogPickSkill')}
              </button>
              {manualFillVisible && (
                <div className="rounded border border-border px-3 py-2.5 space-y-3">
                  <div className="flex items-center justify-between gap-3">
                    <div className="text-sm font-medium text-text-strong">
                      {t('skillWhitelistTemplate.catalogManual')}
                    </div>
                    <button
                      type="button"
                      className="btn sm ghost shrink-0"
                      aria-expanded={manualFillOpen}
                      onClick={() => setManualFillOpen((prev) => !prev)}
                    >
                      {manualFillOpen
                        ? t('skillWhitelistTemplate.catalogManualHide')
                        : t('skillWhitelistTemplate.catalogManualShow')}
                    </button>
                  </div>
                  {manualFillOpen && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      <div className="md:col-span-2">
                        <FieldLabel required>{t('skillWhitelistTemplate.skillId')}</FieldLabel>
                        <LimitedTextInput
                          value={form.skill_id}
                          maxLength={FIELD_MAX_LENGTH.skill_id}
                          onChange={(v) => update('skill_id', v)}
                          placeholder={t('skillWhitelistTemplate.skillIdHintSpi')}
                        />
                      </div>
                      <div>
                        <FieldLabel required>{t('skillWhitelistTemplate.versionId')}</FieldLabel>
                        <LimitedTextInput
                          value={form.version_id}
                          maxLength={FIELD_MAX_LENGTH.version_id}
                          onChange={(v) => update('version_id', v)}
                          placeholder={t('skillWhitelistTemplate.versionIdHint')}
                        />
                      </div>
                      <div className="md:col-span-2">
                        <button type="button" className="btn primary sm" onClick={addManualSpiPending}>
                          {t('skillWhitelistTemplate.addToPending')}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </>
        ) : (
          <>
            <div className="md:col-span-2">
              <FieldLabel required>{t('skillWhitelistTemplate.packageUrl')}</FieldLabel>
              <LimitedTextInput
                value={form.package_url}
                maxLength={FIELD_MAX_LENGTH.package_url}
                onChange={(v) => update('package_url', v)}
                placeholder={t('skillWhitelistTemplate.packageUrlHint')}
              />
            </div>
            <div className="md:col-span-2">
              <FieldLabel>{t('skillWhitelistTemplate.sha256')}</FieldLabel>
              <LimitedTextInput
                value={form.sha256}
                maxLength={64}
                onChange={(v) => update('sha256', v)}
                placeholder={t('skillWhitelistTemplate.sha256Hint')}
              />
            </div>
            <div className="md:col-span-2">
              <button type="button" className="btn primary sm" onClick={addUrlPending}>
                {t('skillWhitelistTemplate.addToPending')}
              </button>
            </div>
          </>
        )}

        {pendingItems.length > 0 && (
          <div className="md:col-span-2 space-y-2">
            <FieldLabel>{t('skillWhitelistTemplate.pendingList', { count: String(pendingItems.length) })}</FieldLabel>
            <div className="max-h-48 overflow-y-auto border rounded">
              {pendingItems.map((item) => (
                <div key={pendingItemKey(item)} className="flex items-start justify-between gap-2 px-3 py-2 border-b last:border-b-0">
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="text-sm text-text-strong">
                      {item.kind === 'spi' ? catalogSkillName(item.item) : item.skillId}
                    </div>
                    {item.kind === 'url' && item.description && (
                      <div className="text-xs text-muted line-clamp-2 break-words" title={item.description}>
                        {item.description}
                      </div>
                    )}
                    <div className="text-xs text-muted">
                      {item.kind === 'spi'
                        ? t('skillWhitelistTemplate.pendingSpiMeta', {
                            source: item.sourceId,
                            version: catalogVersionText(item.item, item.versionId, (version, id) =>
                              t('skillWhitelistTemplate.catalogVersionLabel', { version, versionId: id }),
                            ),
                          })
                        : t('skillWhitelistTemplate.pendingUrlMeta', { url: item.packageUrl })}
                    </div>
                    {item.kind === 'spi' && catalogVersionOptions(item.item, item.versionId).length > 1 && (
                      <select
                        className="select"
                        value={item.versionId}
                        onChange={(event) => {
                          const versionId = event.target.value;
                          setPendingItems((prev) => prev.map((entry) => (
                            entry.kind === 'spi' && pendingItemKey(entry) === pendingItemKey(item)
                              ? { ...entry, versionId }
                              : entry
                          )));
                        }}
                      >
                        {catalogVersionOptions(item.item, item.versionId).map((versionId) => (
                          <option key={versionId} value={versionId}>
                            {catalogVersionText(item.item, versionId, (version, id) =>
                              t('skillWhitelistTemplate.catalogVersionLabel', { version, versionId: id }),
                            )}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>
                  <button
                    type="button"
                    className="btn sm ghost shrink-0"
                    onClick={() => setPendingItems((prev) => prev.filter((entry) => pendingItemKey(entry) !== pendingItemKey(item)))}
                  >
                    {t('skillWhitelistTemplate.pendingRemove')}
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
      {open && catalogOpen && createPortal(
        <div
          className="modal-mask"
          style={{ zIndex: 80 }}
          onClick={() => setCatalogOpen(false)}
        >
          <div
            className="modal-panel animate-rise"
            style={{ maxWidth: 1040, height: '88vh' }}
            role="dialog"
            aria-modal="true"
            aria-label={t('skillWhitelistTemplate.catalogPickerTitle')}
            onClick={(event) => event.stopPropagation()}
          >
            <div className="modal-header">
              <div className="modal-title">{t('skillWhitelistTemplate.catalogPickerTitle')}</div>
              <button
                type="button"
                className="btn ghost sm"
                aria-label="close"
                onClick={() => setCatalogOpen(false)}
              >
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            </div>
            <div className="modal-body flex flex-col gap-3 min-h-0">
              {!catalogFailed && (
                <div className="shrink-0">
                  <LimitedTextInput
                    ariaLabel={t('skillWhitelistTemplate.catalogSearch')}
                    value={catalogQuery}
                    maxLength={256}
                    hideCount
                    onChange={(v) => setCatalogQuery(v)}
                    placeholder={t('skillWhitelistTemplate.catalogSearchHint')}
                  />
                </div>
              )}
              {catalogError && (
                <div
                  role="alert"
                  className="flex items-center justify-between gap-3 rounded border px-3 py-2.5"
                  style={{ borderColor: 'var(--danger)', background: 'var(--danger-subtle)' }}
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-danger">
                      {t('skillWhitelistTemplate.catalogUnavailable')}
                    </p>
                    <p className="text-xs text-muted mt-0.5">
                      {t('skillWhitelistTemplate.catalogManualHint')}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <button
                      type="button"
                      className="btn shrink-0"
                      disabled={catalogBusy}
                      onClick={() => setCatalogReloadKey((key) => key + 1)}
                    >
                      {t('skillWhitelistTemplate.catalogRetry')}
                    </button>
                    <button
                      type="button"
                      className="btn primary shrink-0"
                      onClick={() => {
                        setCatalogOpen(false);
                        setManualFillVisible(true);
                        setManualFillOpen(true);
                      }}
                    >
                      {t('skillWhitelistTemplate.catalogManual')}
                    </button>
                  </div>
                </div>
              )}
              {catalogFailed && catalogBusy && (
                <CatalogLoadingHint label={t('skillWhitelistTemplate.catalogLoading')} />
              )}
              {!catalogFailed && (
                <p className="text-xs text-muted">{t('skillWhitelistTemplate.catalogMultiHint')}</p>
              )}
              {!catalogFailed && (
              <div className="relative flex min-h-48 flex-1 flex-col">
              <div
                key={`${catalogQueryApplied}:${catalogPage}`}
                className={`min-h-48 flex-1 overflow-y-auto border border-border rounded ${
                  catalogBusy && catalogItems.length ? 'pointer-events-none opacity-50' : ''
                }`}
                aria-busy={catalogBusy}
              >
                {catalogBusy && catalogItems.length === 0 && (
                  <CatalogLoadingHint label={t('skillWhitelistTemplate.catalogLoading')} />
                )}
                {!catalogBusy && !catalogError && catalogItems.length === 0 && (
                  <p className="px-3 py-8 text-center text-sm text-muted">{t('skillWhitelistTemplate.catalogEmpty')}</p>
                )}
                {catalogItems.map((item) => {
                  const pick = pickerPicks.find((entry) => entry.item.skill_id === item.skill_id);
                  const selected = Boolean(pick);
                  const alreadyPrebuilt = isSkillAlreadyPrebuilt(item.skill_id);
                  const title = item.display_name || item.name || item.skill_id;
                  const intro = catalogSkillDescription(item);
                  const alias = item.name && item.name !== title && item.name !== item.skill_id ? item.name : '';
                  const versionId = pick ? pick.versionId : defaultCatalogVersion(item);
                  const versions = catalogVersionOptions(item, versionId);
                  const versionText = (id: string) => catalogVersionText(item, id, (version, vid) =>
                    t('skillWhitelistTemplate.catalogVersionLabel', { version, versionId: vid }),
                  );
                  return (
                    <div
                      key={item.skill_id}
                      className={`flex items-start gap-3 border-b border-border last:border-b-0 pr-3 ${
                        selected ? 'bg-[var(--accent-subtle)]' : alreadyPrebuilt ? '' : 'hover:bg-bg-hover'
                      } ${alreadyPrebuilt ? 'opacity-60' : ''}`}
                    >
                      <button
                        type="button"
                        disabled={alreadyPrebuilt}
                        aria-pressed={selected}
                        className={`flex-1 min-w-0 text-left pl-3 py-2.5 ${alreadyPrebuilt ? 'cursor-not-allowed' : ''}`}
                        onClick={() => toggleCatalogPick(item)}
                      >
                        <div className="flex items-start gap-2.5">
                          <input
                            type="checkbox"
                            className="mt-1 shrink-0"
                            checked={selected}
                            disabled={alreadyPrebuilt}
                            readOnly
                            tabIndex={-1}
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                              <span className="text-sm font-semibold text-text-strong break-words">{title}</span>
                              {alias && <span className="mono text-[11px] text-muted break-all">{alias}</span>}
                              {alreadyPrebuilt && (
                                <span className="tag">{t('skillWhitelistTemplate.catalogAlreadyPrebuiltTag')}</span>
                              )}
                            </div>
                            {intro && (
                              <div className="mt-0.5 text-xs text-muted line-clamp-2 break-words" title={intro}>
                                {intro}
                              </div>
                            )}
                          </div>
                        </div>
                      </button>
                      <div className="shrink-0 pt-2.5">
                        {pick && versions.length > 1 ? (
                          <select
                            className="select"
                            style={{ width: 'auto', maxWidth: 200, padding: '2px 8px', fontSize: 12 }}
                            aria-label={t('skillWhitelistTemplate.catalogSelectVersion')}
                            value={pick.versionId}
                            onChange={(event) => updatePickerVersion(item.skill_id, event.target.value)}
                          >
                            {versions.map((id) => (
                              <option key={id} value={id}>{versionText(id)}</option>
                            ))}
                          </select>
                        ) : versionId && (
                          <span className="mono text-xs text-muted">{versionText(versionId)}</span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
              {catalogBusy && catalogItems.length > 0 && (
                <CatalogLoadingHint overlay label={t('skillWhitelistTemplate.catalogLoading')} />
              )}
              </div>
              )}
              {pickerPicks.some((pick) => !catalogItems.some((item) => item.skill_id === pick.item.skill_id)) && (
                <div className="space-y-2 max-h-40 shrink-0 overflow-y-auto">
                  <FieldLabel>
                    {t('skillWhitelistTemplate.catalogSelectedCount', { count: String(pickerPicks.length) })}
                  </FieldLabel>
                  {pickerPicks
                    .filter((pick) => !catalogItems.some((item) => item.skill_id === pick.item.skill_id))
                    .map((pick) => {
                      const versions = catalogVersionOptions(pick.item, pick.versionId);
                      const versionText = (id: string) => catalogVersionText(pick.item, id, (version, vid) =>
                        t('skillWhitelistTemplate.catalogVersionLabel', { version, versionId: vid }),
                      );
                      return (
                        <div key={pick.item.skill_id} className="flex items-center justify-between gap-3">
                          <span className="text-xs font-medium text-text-strong truncate">{catalogSkillName(pick.item)}</span>
                          {versions.length > 1 ? (
                            <select
                              className="select shrink-0"
                              style={{ width: 'auto', maxWidth: 200, padding: '2px 8px', fontSize: 12 }}
                              aria-label={t('skillWhitelistTemplate.catalogSelectVersion')}
                              value={pick.versionId}
                              onChange={(event) => updatePickerVersion(pick.item.skill_id, event.target.value)}
                            >
                              {versions.map((id) => (
                                <option key={id} value={id}>{versionText(id)}</option>
                              ))}
                            </select>
                          ) : (
                            <span className="mono text-xs text-muted shrink-0">{versionText(pick.versionId)}</span>
                          )}
                        </div>
                      );
                    })}
                </div>
              )}
              {!catalogFailed && (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn sm ghost"
                  disabled={catalogBusy || catalogPage <= 1}
                  onClick={() => setCatalogPage((page) => Math.max(1, page - 1))}
                >
                  {t('skillWhitelistTemplate.catalogPrev')}
                </button>
                <span className="text-xs text-muted">
                  {catalogTotal == null
                    ? t('skillWhitelistTemplate.catalogPage', { page: String(catalogPage) })
                    : t('skillWhitelistTemplate.catalogPageTotal', {
                        page: String(catalogPage),
                        pages: String(Math.max(1, Math.ceil(catalogTotal / 20))),
                        total: String(catalogTotal),
                      })}
                </span>
                <button
                  type="button"
                  className="btn sm ghost"
                  disabled={catalogBusy || (!catalogNextPage && !(catalogTotal != null && catalogPage * 20 < catalogTotal))}
                  onClick={() => setCatalogPage((page) => page + 1)}
                >
                  {t('skillWhitelistTemplate.catalogNext')}
                </button>
              </div>
              )}
            </div>
            <div className="modal-footer">
              <button type="button" className="btn ghost" onClick={() => setCatalogOpen(false)}>
                {t('common.cancel')}
              </button>
              {(!catalogFailed || pickerPicks.length > 0) && (
              <button
                type="button"
                className="btn primary"
                disabled={pickerPicks.length === 0 || pickerPicks.some((pick) => !pick.versionId.trim())}
                onClick={confirmCatalogPicker}
              >
                {pickerPicks.length > 1
                  ? t('skillWhitelistTemplate.catalogAddMulti', { count: String(pickerPicks.length) })
                  : t('skillWhitelistTemplate.catalogAdd')}
              </button>
              )}
            </div>
          </div>
        </div>,
        document.body,
      )}
    </Modal>
  );
}
