import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Switch } from '../../components/Switch';
import type { MemoryChange, MemoryImport, MemorySpec, MemoryState } from '../../services/api';
import { MemoryNativeEditor, ModeButtons, TemplateOptions } from './MemoryNativeEditor';

type Pod = MemoryState['pods'][number];
type Props = {
  data: MemoryState;
  pod?: Pod;
  restored?: MemorySpec;
  busy: boolean;
  preview: (change: MemoryChange) => void;
  parse: (content: string) => Promise<MemoryImport>;
};

export function profileFor(profiles: MemoryState['profiles'], pod?: Pod) {
  return profiles.find(p => pod
    ? p.target_type === 'pod' && p.target_key === pod.pod_name && (!p.ephemeral || p.pod_uid === pod.pod_uid)
    : p.target_type === 'cluster');
}

function ArrayInput({ title, value, placeholder, change }: {
  title: string; value: MemorySpec[string]; placeholder: string; change: (items: string[]) => void;
}) {
  const [text, setText] = useState<string>();
  return <input aria-label={title} className="input" placeholder={placeholder}
    value={text ?? (Array.isArray(value) ? value.join(', ') : '')}
    onBlur={() => setText(undefined)} onChange={e => {
      const raw = e.target.value;
      setText(raw);
      change(raw.split(',').map(v => v.trim()).filter(Boolean));
    }} />;
}

export function MemoryEditor({ data, pod, restored, busy, preview, parse }: Props) {
  const { i18n, t: translate } = useTranslation();
  const zh = i18n.language.startsWith('zh');
  const lang = zh ? 'zh' : 'en';
  const t = (cn: string, en: string) => zh ? cn : en;
  const current = profileFor(data.profiles, pod);
  const baseline = profileFor(data.profiles)?.spec ?? {};
  const { schema } = data;
  const fields = schema?.properties ?? {};
  const available = Object.keys(fields).filter(k => !pod || (fields[k].pod_override &&
    fields[k].binding !== 'embedding_template' && (!pod.ephemeral || fields[k].apply === 'hot')));
  const split = (values: MemorySpec, advanced: boolean) =>
    Object.fromEntries(Object.entries(values).filter(([k]) => (fields[k]?.display === 'advanced') === advanced));
  function draft(spec: MemorySpec) {
    return { spec, revision: current?.revision ?? 0 };
  }
  const [editing, setEditing] = useState(() => restored ? draft(restored) : undefined);
  const [native, setNative] = useState(!schema);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const saved = current?.spec ?? {};
  function changedKeys(values: MemorySpec) {
    return new Set(Object.keys({ ...saved, ...values }).filter(key => {
      const before = saved[key], after = values[key];
      return Array.isArray(before) && Array.isArray(after)
        ? before.length !== after.length || before.some((item, i) => item !== after[i])
        : before !== after;
    }));
  }
  const spec = editing?.spec ?? saved;
  const dirtyKeys = changedKeys(spec);
  const editor = editing && (native || dirtyKeys.size > 0) ? editing : draft(saved);
  const { revision } = editor;
  const changed = revision !== (current?.revision ?? 0);
  const name = pod?.pod_name ?? '';
  const disabled = busy || !data.publish_allowed || changed;
  const complete = !pod || (Object.keys(spec).length > 0 && !Object.values(spec).includes(''));
  const canPreview = !disabled && complete && (dirtyKeys.size > 0 || (!pod && !current));
  const lockedPods = data.online ? data.pods.filter(p => p.apply_state !== 'unreachable' &&
    ((p.accepted_release_revision ?? 0) > 0 || (p.applied_release_revision ?? 0) > 0 || p.has_existing_vector_index === true)) : [];
  const lockedModel = lockedPods.find(p => p.embedder?.model && p.embedder.dimension)?.embedder;
  const label = (key: string) => fields[key]?.label[lang] ?? key;
  function edit(values: MemorySpec) {
    // A reverted draft should follow the next refresh without pinning an old revision.
    setEditing(changedKeys(values).size ? { spec: values, revision } : undefined);
  }
  function update(key: string, value?: MemorySpec[string]) {
    const next = { ...spec };
    if (value === undefined) delete next[key];
    else next[key] = value;
    edit(next);
  }
  function submit(values: MemorySpec) {
    if (disabled) return;
    preview({ method: 'PUT', pod: name, pod_uid: pod?.pod_uid, expected_revision: revision,
      spec: split(values, false), advanced: split(values, true) });
  }

  function control(key: string) {
    const field = fields[key];
    const value = spec[key] ?? '';
    const empty = pod ? '' : undefined;
    const fallback = (pod ? baseline[key] : undefined) ?? field.default;
    const options = field.binding === 'model_template' ? data.llm_template_ids : data.embedder_template_ids;
    const parent = field.binding ? options.find(o => o.template_id === fallback)?.template_name
      : Array.isArray(fallback) ? fallback.join(', ') || undefined : fallback;
    const hint = [
      field.minimum != null && '≥ ' + field.minimum, field.exclusiveMinimum != null && '> ' + field.exclusiveMinimum,
      field.maximum != null && '≤ ' + field.maximum, field.unit?.[lang],
    ].filter(Boolean).join(' ');
    const display = (v: unknown) => typeof v === 'boolean' ? (v ? t('开启', 'On') : t('关闭', 'Off')) : String(v);
    const title = label(key);
    return <div key={key} className="min-w-0 flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span>{title}</span>
        {dirtyKeys.has(key) && <span role="img" className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent"
          aria-label={translate('memoryService.modified')} title={translate('memoryService.modified')} />}
        {field.apply === 'restart_required' && <span className="pill sm warn">{t('需重启', 'Restart required')}</span>}
        {key in spec &&
          <button type="button" className="text-xs text-muted hover:text-accent hover:underline" onClick={() => update(key)}>
            {pod ? t('移除', 'Remove') : t('恢复默认', 'Reset to default')}</button>}
      </div>
      {field.binding ? <select aria-label={title} required={!!pod} className="select" value={String(value)}
        onChange={e => update(key, e.target.value || empty)}>
        <option value="">{pod ? translate('memoryService.selectTemplate') : t('使用部署默认值', 'Deployment default')}</option>
        <TemplateOptions data={data} field={key} zh={zh} />
      </select> : field.type === 'boolean' ?
        <Switch aria-label={title} checked={Boolean(spec[key] ?? fallback)} onChange={v => update(key, v)} /> :
        field.enum ? <select aria-label={title} className="select" required={!!pod} value={String(value)}
          onChange={e => update(key, e.target.value || empty)}>
          {!pod && <option value="">{t('默认', 'Default')}{fallback != null && ' · ' + display(fallback)}</option>}
          {field.enum.map(v => <option key={v} value={v}>{v}</option>)}
        </select> : field.type === 'array' ?
          <ArrayInput title={title} value={value} placeholder={t('用逗号分隔', 'Comma-separated')}
            change={items => update(key, items)} /> :
        field.type === 'string' ?
          <input aria-label={title} className="input" value={String(value)} required={!!pod}
            placeholder={String(fallback ?? '')} onChange={e => update(key, e.target.value || empty)} /> :
          <input aria-label={title} className="input" type="number" min={field.minimum ?? field.exclusiveMinimum}
            max={field.maximum} step={field.type === 'integer' ? 1 : 'any'} value={String(value)} required={!!pod}
            placeholder={String(fallback ?? '')} onChange={e => update(key, e.target.value ? Number(e.target.value) : empty)} />}
      {(parent != null || hint || field.help?.[lang]) && <p className="text-xs text-muted leading-snug">
        {[parent != null && (pod ? t('集群默认值', 'Cluster default') : t('默认值', 'Default')) + ' ' + display(parent),
          hint, field.help?.[lang]].filter(Boolean).join(' · ')}
      </p>}
      {field.binding === 'embedding_template' && lockedPods.length > 0 && <p className="text-xs text-warn">
        {lockedModel ? translate('memoryService.embedderLocked', { model: lockedModel.model, dimension: lockedModel.dimension })
          : translate('memoryService.embedderLockedUnknown')}
      </p>}
    </div>;
  }

  const conflict = changed && <div role="alert">{t('此配置已被修改，请放弃修改后重试。', 'The profile changed. Discard edits and retry.')}</div>;
  if (!pod && (native || !schema)) return <>
    {conflict}
    <MemoryNativeEditor zh={zh} spec={spec} data={data} parse={parse} busy={busy} disabled={disabled}
      onEdit={() => { setEditing(editor); setNative(true); }}
      apply={(values, inspect) => {
        if (inspect) {
          // Cancelling a preview keeps the native text and its original revision.
          setEditing({ spec: values, revision });
          submit(values);
        } else {
          edit(values);
          setNative(false);
        }
      }}
      reset={() => { setEditing(undefined); setNative(!schema); }} />
  </>;
  const groups = schema?.groups.map(group => ({
    ...group, keys: available.filter(k => fields[k].group === group.id && fields[k].display === 'basic'),
  })).filter(group => group.keys.length) ?? [];
  const advanced = available.filter(k => fields[k].display === 'advanced');
  const grid = (keys: string[]) =>
    <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5 gap-y-3">{keys.map(control)}</div>;
  const modeSwitch = !pod && <ModeButtons zh={zh} native={false} disabled={busy} toggle={() => {
    setEditing(editor);
    setNative(true);
  }} />;
  return <form className="flex flex-col gap-4" onSubmit={e => { e.preventDefault(); if (canPreview) submit(spec); }}>
    <fieldset disabled={busy} className={'min-w-0 flex flex-col gap-4' + (pod ? '' : ' card w-full')}>
      {pod ? <>
        <p className="text-sm text-muted">{t('未覆盖的字段继承集群默认值。', 'Unspecified fields inherit cluster defaults.')}</p>
        {available.filter(k => k in spec).map(control)}
        <select className="select" aria-label={t('添加覆盖项', 'Add override')} value="" onChange={e => {
          const key = e.target.value;
          const field = fields[key];
          const initial = field.type === 'boolean' ? false : field.type === 'array' ? [] : field.enum?.[0] ?? '';
          update(key, baseline[key] ?? field.default ?? initial);
        }}>
          <option value="" disabled>{t('＋ 添加覆盖项', '+ Add override')}</option>
          {available.filter(k => !(k in spec)).map(k => <option key={k} value={k}>{label(k)}</option>)}
        </select>
        {Object.keys(spec).some(k => fields[k]?.binding === 'model_template' || k === 'auto_extract') &&
          <p role="alert">{t('灰度可能写入共享记忆。撤销配置不会撤销已写入的记忆。', 'Overrides may persist shared memories. Removing overrides does not undo writes.')}</p>}
      </> : <>
        {!groups.length && modeSwitch && <div className="flex justify-end">{modeSwitch}</div>}
        {groups.map((group, i) => <section key={group.id} className={i ? 'min-w-0 border-t pt-4' : 'min-w-0'}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-semibold">{group.label[lang]}</h4>
            {i === 0 && modeSwitch}
          </div>
          {grid(group.keys)}
        </section>)}
        {advanced.length > 0 && <section className="min-w-0 border-t pt-4">
          <h4>
            <button type="button" className="flex w-fit items-center gap-1.5 font-semibold hover:text-accent"
              aria-expanded={advancedOpen} onClick={() => setAdvancedOpen(open => !open)}>
              <svg className={'h-4 w-4 transition-transform' + (advancedOpen ? ' rotate-90' : '')}
                viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} aria-hidden>
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
              </svg>
              {translate('memoryService.advancedParameters', {
                configured: advanced.filter(k => k in spec).length, total: advanced.length,
              })}
            </button>
          </h4>
          {advancedOpen && <div className="mt-3">{grid(advanced)}</div>}
        </section>}
      </>}
      {conflict}
      <div className="flex flex-wrap items-center justify-end gap-2 border-t pt-4">
        {dirtyKeys.size > 0 && <span role="status" className="mr-auto text-sm text-accent">
          {translate('memoryService.unsavedChanges', { count: dirtyKeys.size })}
        </span>}
        {pod && current && <button type="button" className="btn danger mr-auto" disabled={disabled}
          onClick={() => preview({ method: 'DELETE', pod: name, expected_revision: revision })}>
          {t('撤销全部覆盖', 'Remove all overrides')}</button>}
        <button type="button" className="btn ghost" disabled={!dirtyKeys.size} onClick={() => setEditing(undefined)}>
          {t('放弃修改', 'Discard changes')}</button>
        <button className="btn primary" disabled={!canPreview}>{t('预览变更', 'Preview changes')}</button>
      </div>
    </fieldset>
  </form>;
}
