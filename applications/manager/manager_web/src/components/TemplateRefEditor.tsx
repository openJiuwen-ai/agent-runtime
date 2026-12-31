import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { HintTooltip } from './HintTooltip';
import { GuideLink } from './GuideLink';
import { useEditorPresentation, useInlineEditor } from './InlineEditorContext';
import { ReadOnlyEditorActions } from './Modal';
import { TemplateResourceEditor } from './TemplateResourceEditor';
import { bumpGuideRevision } from '../stores/guideStore';
import './AgentCapabilityCards.css';
import {
  TEMPLATE_REF_EDITOR_SLOTS,
  isMultiValueTemplateRefSlot,
  isTemplateRefEditorSlot,
  mergeSourceConfigEditorIds,
  parseRefChain,
  sourceConfigKindById,
  splitSourceConfigEditorIds,
  type TemplateRefEditorSlot,
  type TemplateRefMap,
} from '../utils/templateRef';
import { SLOT_CONFIG_PATH, SLOT_HINT_PAGE_KEY } from '../utils/slotCatalogNav';

import { loadTemplateOptions, type TemplateOption, type TemplateOptionMap } from '../services/templateOptions';
export { loadTemplateOptions } from '../services/templateOptions';

function SelectChevron({ open = false }: { open?: boolean }) {
  return (
    <svg
      className={`h-4 w-4 shrink-0 text-muted transition-transform ${open ? 'rotate-180' : ''}`}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      aria-hidden
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
    </svg>
  );
}

interface TemplateRefEditorProps {
  label?: string;
  resourceLinksInNewTab?: boolean;
  collapseOptional?: boolean;
  optionalContent?: ReactNode;
  optionalSelectedCount?: number;
  expandOptional?: boolean;
  hint?: string;
  required?: boolean;
  /** 星号标注在指定槽位标签右侧（如 default_model），而非整体标题 */
  requiredSlots?: readonly string[];
  value: TemplateRefMap;
  onChange: (value: TemplateRefMap) => void;
  refreshNonce?: number;
  /** 隐藏内置标题行（由外层统一放标题与刷新/保存） */
  hideHeading?: boolean;
  /** 变化时触发模板选项重新加载，供外层刷新按钮使用 */
  reloadToken?: number;
}

function extractTemplateIds(refs: string[] | undefined): string[] {
  if (!refs?.length) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const ref of refs) {
    for (const segment of parseRefChain(ref).segments) {
      const id = segment.mode === 'template' ? segment.templateId.trim() : '';
      if (!id || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

function editorValueFromMap(
  value: TemplateRefMap,
  options?: TemplateOptionMap,
): Record<TemplateRefEditorSlot, string[]> {
  const out = {} as Record<TemplateRefEditorSlot, string[]>;
  for (const slot of TEMPLATE_REF_EDITOR_SLOTS) {
    const ids = extractTemplateIds(value[slot]);
    out[slot] = isMultiValueTemplateRefSlot(slot) ? ids : ids.slice(0, 1);
  }
  const sourceIds = mergeSourceConfigEditorIds(out.source_config ?? [], out.connector_source ?? []);
  if (options) {
    const split = splitSourceConfigEditorIds(sourceIds, sourceConfigKindById({
      sourceKindById: options.sourceKindById,
      source_config: Array.isArray(options.source_config) ? options.source_config : [],
      connector_source: Array.isArray(options.connector_source) ? options.connector_source : [],
    }));
    out.source_config = split.skillIds;
    out.connector_source = split.connectorIds;
  } else {
    out.source_config = sourceIds;
    out.connector_source = [];
  }
  return out;
}

function extraSlotsFromMap(value: TemplateRefMap): TemplateRefMap {
  const extra: TemplateRefMap = {};
  for (const [slot, refs] of Object.entries(value)) {
    if (slot === 'service_config') continue;
    if (!isTemplateRefEditorSlot(slot) && refs?.length) extra[slot] = refs;
  }
  return extra;
}

function serializeEditorValue(
  editor: Record<TemplateRefEditorSlot, string[]>,
  extra: TemplateRefMap,
): TemplateRefMap {
  const out: TemplateRefMap = { ...extra };
  for (const slot of TEMPLATE_REF_EDITOR_SLOTS) {
    if (slot === 'connector_source') continue;
    const ids = editor[slot].map((id) => id.trim()).filter(Boolean);
    if (ids.length) out[slot] = ids;
    else delete out[slot];
  }
  const sourceIds = mergeSourceConfigEditorIds(editor.source_config ?? [], editor.connector_source ?? []);
  if (sourceIds.length) out.source_config = sourceIds;
  else delete out.source_config;
  delete out.connector_source;
  return out;
}

function CheckboxSelect({
  options,
  selected,
  onChange,
  label,
  emptyMessage,
  loading = false,
}: {
  label: string;
  emptyMessage: string;
  options: TemplateOption[];
  selected: string[];
  onChange: (ids: string[]) => void;
  loading?: boolean;
}) {
  const { t } = useTranslation();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [popoverEl, setPopoverEl] = useState<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const optionIds = useMemo(() => new Set(options.map((o) => o.template_id)), [options]);
  const orphanIds = loading ? [] : selected.filter((id) => !optionIds.has(id));
  const deletedLabel = (id: string) => t('policies.templateRef.deletedOption', { id });
  const labelById = useMemo(() => {
    const map = new Map(options.map((o) => [o.template_id, o.label]));
    for (const id of orphanIds) map.set(id, deletedLabel(id));
    return map;
  }, [options, orphanIds, t]);

  const positionPopover = useCallback(() => {
    const trigger = triggerRef.current;
    const el = popoverEl;
    if (!trigger || !el) return;
    const r = trigger.getBoundingClientRect();
    const maxH = 224;
    const spaceBelow = window.innerHeight - r.bottom;
    const openUp = spaceBelow < Math.min(maxH, 160) && r.top > spaceBelow;
    // 与触发器同宽，并限制不超过视口，避免长模型名把菜单撑出对话框
    const width = Math.max(0, Math.min(r.width, window.innerWidth - r.left - 16));
    el.style.inset = 'auto';
    el.style.margin = '0';
    el.style.left = `${r.left}px`;
    el.style.width = `${width}px`;
    el.style.maxWidth = `${width}px`;
    el.style.maxHeight = `${maxH}px`;
    if (openUp) {
      el.style.bottom = `${window.innerHeight - r.top + 4}px`;
      el.style.top = 'auto';
    } else {
      el.style.top = `${r.bottom + 4}px`;
      el.style.bottom = 'auto';
    }
  }, [popoverEl]);

  const close = useCallback(() => {
    const el = popoverEl;
    if (el && 'hidePopover' in el) {
      try {
        (el as HTMLElement).hidePopover();
      } catch {
        /* already closed */
      }
    }
    setOpen(false);
  }, [popoverEl]);

  const toggleOpen = () => {
    const el = popoverEl;
    if (el && 'showPopover' in el) {
      if (open) close();
      else {
        positionPopover();
        (el as HTMLElement).showPopover();
        setOpen(true);
      }
      return;
    }
    setOpen((v) => !v);
  };

  useEffect(() => {
    if (popoverEl && 'showPopover' in popoverEl) {
      popoverEl.setAttribute('popover', 'manual');
    }
  }, [popoverEl]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target) || popoverEl?.contains(target)) return;
      close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', positionPopover);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', positionPopover);
    };
  }, [open, close, positionPopover, popoverEl]);

  const toggle = (id: string) => {
    if (options.some((option) => option.template_id === id && option.readOnly)) return;
    onChange(selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id]);
  };

  const display = selected.length
    ? selected.map((id) => labelById.get(id) ?? id).join(', ')
    : options.length ? t('policies.templateRef.none') : emptyMessage;
  const selectable = options.filter((option) => !option.readOnly || selected.includes(option.template_id));
  const items = [...orphanIds.map((id) => ({ template_id: id, label: deletedLabel(id), readOnly: false })), ...selectable];

  return (
    <div className="relative w-full min-w-0 max-w-full">
      <button
        ref={triggerRef}
        type="button"
        className="select flex h-10 w-full min-w-0 max-w-full cursor-pointer items-center justify-between gap-2 overflow-hidden pr-3 text-left"
        onClick={toggleOpen}
        aria-expanded={open}
        aria-label={label}
      >
        <span className={`min-w-0 flex-1 overflow-hidden text-ellipsis whitespace-nowrap ${selected.length ? '' : 'text-muted'}`} title={selected.length ? display : undefined}>{display}</span>
        <SelectChevron open={open} />
      </button>
      <div
        ref={setPopoverEl}
        className="dropdown-menu-surface fixed z-[80] max-h-56 w-full min-w-0 overflow-x-hidden overflow-y-auto"
      >
        {items.length === 0 ? (
          <div className="px-3 py-2 text-xs text-muted">{emptyMessage}</div>
        ) : (
          items.map((opt) => (
            <label
              key={opt.template_id}
              className="dropdown-menu-option flex min-w-0 max-w-full items-center gap-2 overflow-hidden"
            >
              <input
                type="checkbox"
                className="shrink-0"
                checked={selected.includes(opt.template_id)}
                disabled={opt.readOnly}
                onChange={() => toggle(opt.template_id)}
              />
              <span className="min-w-0 flex-1 overflow-hidden text-ellipsis whitespace-nowrap" title={opt.label}>{opt.label}</span>
            </label>
          ))
        )}
      </div>
    </div>
  );
}

export function TemplateRefEditor({
  label,
  resourceLinksInNewTab = false,
  collapseOptional = false,
  optionalContent,
  optionalSelectedCount = 0,
  expandOptional = false,
  hint,
  required,
  requiredSlots,
  value,
  onChange,
  refreshNonce = 0,
  hideHeading = false,
  reloadToken = 0,
}: TemplateRefEditorProps) {
  const { t } = useTranslation();
  const inline = useInlineEditor();
  const presentation = useEditorPresentation();
  const [editor, setEditor] = useState(() => editorValueFromMap(value));
  const extraSlotsRef = useRef<TemplateRefMap>(extraSlotsFromMap(value));
  const [templateOptions, setTemplateOptions] = useState<TemplateOptionMap>({ sourceKindById: {} });
  const [loadingTemplates, setLoadingTemplates] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [optionalOpen, setOptionalOpen] = useState(false);
  const [resourceEditor, setResourceEditor] = useState<{ slot: TemplateRefEditorSlot; templateId?: string } | null>(null);
  useEffect(() => { if (expandOptional) setOptionalOpen(true); }, [expandOptional]);
  useEffect(() => {
    if (reloadToken > 0) setRevision((v) => v + 1);
  }, [reloadToken]);

  const emit = useCallback(
    (next: Record<TemplateRefEditorSlot, string[]>, changedSlot: TemplateRefEditorSlot) => {
      setEditor(next);
      // A selection edits only its own slot. Preserve imported fallback/dynamic
      // references in other slots instead of flattening them as a side effect.
      const serialized = serializeEditorValue(next, extraSlotsRef.current);
      const updated = { ...value };
      const persistSlot = changedSlot === 'connector_source' ? 'source_config' : changedSlot;
      if (serialized[persistSlot]?.length) updated[persistSlot] = serialized[persistSlot];
      else delete updated[persistSlot];
      delete updated.connector_source;
      onChange(updated);
    },
    [onChange, value],
  );

  useEffect(() => {
    extraSlotsRef.current = extraSlotsFromMap(value);
    setEditor((current) => {
      const next = editorValueFromMap(value, templateOptions);
      return JSON.stringify(current) === JSON.stringify(next) ? current : next;
    });
  }, [value, templateOptions]);

  useEffect(() => {
    let cancelled = false;
    setLoadingTemplates(true);
    setLoadError(null);
    void loadTemplateOptions()
      .then((opts) => {
        if (!cancelled) setTemplateOptions(opts);
      })
      .catch((error: Error) => { if (!cancelled) setLoadError(error.message); })
      .finally(() => {
        if (!cancelled) setLoadingTemplates(false);
      });
    return () => {
      cancelled = true;
    };
  }, [revision, refreshNonce]);

  const setSlotIds = (slot: TemplateRefEditorSlot, ids: string[]) => {
    emit({ ...editor, [slot]: ids }, slot);
  };
  const emptyMessage = loadingTemplates
    ? t('policies.templateRef.loadingTemplates')
    : loadError ? t('templateRefEditor.templatesFailedToLoadRefreshTo')
      : t('templateRefEditor.noTemplatesAvailable');
  const optionalHint = t('templateRefEditor.addModelsSkillsToolsAndExtensions');

  const slotDescription: Record<TemplateRefEditorSlot, string> = {
    default_model: t('templateRefEditor.selectOneOrMoreModelsFor'),
    video_model: t('templateRefEditor.chooseAModelForVideoUnderstanding'),
    audio_model: t('templateRefEditor.chooseAModelForAudioUnderstanding'),
    vision_model: t('templateRefEditor.chooseAModelForImageUnderstanding'),
    image_gen_model: t('templateRefEditor.chooseAModelForImageGeneration'),
    skill_prebuilt: t('templateRefEditor.selectOneOrMorePrebuiltSkills'),
    source_config: t('templateRefEditor.selectOneOrMoreSkillSources'),
    connector_source: t('templateRefEditor.selectOneOrMoreConnectorSources'),
    mcp: t('templateRefEditor.selectOneOrMorePresetConnectors'),
    permissions: t('templateRefEditor.setTheToolSafetyPolicyFor'),
    execution_guard: t('templateRefEditor.setRepeatDetectionTransientRetriesAnd'),
    advanced_config: t('templateRefEditor.enableProgressiveToolsA4pAndOther'),
    a2ui: t('templateRefEditor.chooseAnA2uiRecipeThatDecides'),
    recommendation: t('templateRefEditor.chooseARecommendationRecipeForTopic'),
    react: t('templateRefEditor.chooseTheReactRuntimePolicyTemplate'),
    embedding_model: t('templateRefEditor.chooseAModelForTextEmbeddings'),
    expert_package: t('templateRefEditor.chooseTheExpertsAndGroupsPublished'),
    extension_config: t('templateRefEditor.combineOneOrMoreReusableExtension'),
  };
  const renderSlot = (slot: TemplateRefEditorSlot) => {
    const options = Array.isArray(templateOptions[slot]) ? templateOptions[slot] : [];
    const selected = editor[slot] ?? [];
    const multi = isMultiValueTemplateRefSlot(slot);
    const configPath = SLOT_CONFIG_PATH[slot];
    const hintPageKey = SLOT_HINT_PAGE_KEY[slot];
    const title = t(`policies.templateRef.slots.${slot}`, { defaultValue: slot });
    const isRequired = requiredSlots?.includes(slot);
    return <section key={slot} className="agent-capability-card" aria-label={title}>
      <div className="agent-capability-card__header">
        <div className="agent-capability-card__heading"><strong>{title}{isRequired ? <span className="text-danger ml-1" aria-hidden="true">*</span> : ` · ${t('redesign.workbench.optionalTag')}`}</strong><p>{slotDescription[slot]}</p></div>
        {inline ? <button type="button" className="btn sm agent-capability-card__link" onClick={() => setResourceEditor({ slot })}>+ {t('templateRefEditor.new')}</button> : configPath && hintPageKey && (resourceLinksInNewTab
          ? <a href={`/manager${configPath}`} target="_blank" rel="noopener noreferrer" className="btn sm agent-capability-card__link">{t('guide.gotoPageLink', { page: t(hintPageKey) })} ↗</a>
          : <HintTooltip text={t('guide.gotoPageLink', { page: t(hintPageKey) })}><GuideLink page={t(hintPageKey)} to={configPath} className="btn sm agent-capability-card__link" /></HintTooltip>)}
      </div>
      {multi ? <CheckboxSelect label={title} emptyMessage={emptyMessage} options={options} selected={selected} onChange={(ids) => setSlotIds(slot, ids)} loading={loadingTemplates} /> : <select
        className="select h-10 w-full" aria-label={title} value={selected[0] ?? ''}
        onChange={(e) => setSlotIds(slot, e.target.value ? [e.target.value] : [])}>
        <option value="" disabled={!options.length && !selected.length}>{options.length || selected.length ? t('policies.templateRef.none') : emptyMessage}</option>
        {selected[0] && !loadingTemplates && !options.some((option) => option.template_id === selected[0]) && <option value={selected[0]}>{t('policies.templateRef.deletedOption', { id: selected[0] })}</option>}
        {selected[0] && loadingTemplates && !options.some((option) => option.template_id === selected[0]) && <option value={selected[0]}>{selected[0]}</option>}
        {options.map(option => <option key={option.template_id} value={option.template_id}>{option.label}</option>)}
      </select>}
      {inline && selected.length > 0 && <div className="mt-2 flex flex-wrap gap-2">
        {selected.map(id => <button key={id} type="button" className="btn ghost sm" onClick={() => setResourceEditor({ slot, templateId: id })}>
          {t('templateRefEditor.viewDetails')}{multi ? ` · ${options.find(item => item.template_id === id)?.label ?? id}` : ''}
        </button>)}
      </div>}
    </section>;
  };
  const optionalCount = TEMPLATE_REF_EDITOR_SLOTS.filter(slot => !requiredSlots?.includes(slot) && editor[slot]?.length).length + optionalSelectedCount;

  return (
    <div className="agent-capabilities">
      {!hideHeading ? (
        <div className="agent-capabilities__heading">
          <div>
            <strong className="text-sm">
              {label ?? t('policies.templateRef.title')}
              {required ? <span className="text-danger ml-0.5" aria-hidden="true">*</span> : null}
            </strong>
            {hint ? <p className="text-xs text-muted mt-1">{hint}</p> : null}
          </div>
          <button
            type="button"
            className="btn sm"
            disabled={loadingTemplates}
            onClick={() => setRevision((v) => v + 1)}
          >
            {t('common.refresh')}
          </button>
        </div>
      ) : null}
      {resourceLinksInNewTab && !inline && <p className="text-xs text-muted">{t('agentTemplate.resourceTabHint')}</p>}
      {loadError && <div role="alert" className="text-danger text-sm">{t('errors.loadFailed', { detail: loadError })}</div>}
      {loadingTemplates && <div className="text-xs text-muted">{t('policies.templateRef.loadingTemplates')}</div>}
      {(collapseOptional ? TEMPLATE_REF_EDITOR_SLOTS.filter(slot => requiredSlots?.includes(slot)) : TEMPLATE_REF_EDITOR_SLOTS).map(renderSlot)}
      {collapseOptional ? <>
        <button type="button" className="agent-capabilities__toggle" aria-expanded={optionalOpen} onClick={() => setOptionalOpen(value => !value)}>
          <span className="agent-capabilities__toggle-copy"><strong>{t('agentTemplate.optionalResources')}</strong><small title={optionalHint}>{optionalHint}</small></span>
          <span className="agent-capabilities__toggle-state">{optionalCount > 0 && <span className="tag">{t('templateRefEditor.configured', { optionalCount })}</span>}<SelectChevron open={optionalOpen} /></span>
        </button>
        <div className="agent-capabilities__optional" hidden={!optionalOpen}>
          {TEMPLATE_REF_EDITOR_SLOTS.filter(slot => !requiredSlots?.includes(slot)).map(renderSlot)}
          {optionalContent}
        </div>
      </> : optionalContent}
      {inline && presentation.readOnly && <ReadOnlyEditorActions>
        {TEMPLATE_REF_EDITOR_SLOTS.filter(slot => editor[slot]?.length).map(slot => <div key={slot} className="inline-editor-linked-resources">
          <strong>{t(`policies.templateRef.slots.${slot}`, { defaultValue: slot })}</strong>
          {(editor[slot] ?? []).map(id => <button type="button" className="btn sm" key={id} onClick={() => setResourceEditor({ slot, templateId: id })}>{t('templateRefEditor.viewDetails')} · {(Array.isArray(templateOptions[slot]) ? templateOptions[slot] : []).find(item => item.template_id === id)?.label ?? id}</button>)}
        </div>)}
      </ReadOnlyEditorActions>}
      {resourceEditor && <TemplateResourceEditor key={`${resourceEditor.slot}:${resourceEditor.templateId ?? 'new'}`} {...resourceEditor}
        onClose={() => setResourceEditor(null)}
        onSaved={(id, name, batch) => {
          const slot = resourceEditor.slot;
          const multi = isMultiValueTemplateRefSlot(slot);
          const saved = multi && batch?.length ? batch : [{ id, label: name }];
          const savedIds = saved.map(item => item.id);
          setTemplateOptions(current => ({ ...current, [slot]: [
            ...(Array.isArray(current[slot]) ? current[slot] : []).filter(item => !savedIds.includes(item.template_id)),
            ...saved.map(item => ({ template_id: item.id, label: `${item.label} (${item.id})` })),
          ] }));
          setSlotIds(slot, multi ? [...new Set([...(editor[slot] ?? []), ...savedIds])] : [id]);
          setResourceEditor(null);
          setRevision(current => current + 1);
          bumpGuideRevision();
        }} />}
    </div>
  );
}
