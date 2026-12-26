import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ApiError, type MemoryImport, type MemorySpec, type MemoryState } from '../../services/api';
import { downloadConfig, managedDraft, nativeConfig, parsePayload, readNative, serialize, type Format } from './memoryNative';

export function ModeButtons({ zh, native, disabled, toggle }: {
  zh: boolean; native: boolean; disabled: boolean; toggle: () => void;
}) {
  return <div className="inline-flex w-fit items-center rounded-lg border p-0.5 text-xs">
    {[zh ? '表单视图' : 'Form', 'YAML / JSON'].map((name, i) => {
      const active = Boolean(i) === native;
      return <button key={name} type="button"
        className={active ? 'rounded-md bg-[var(--bg-subtle,rgba(128,128,128,0.12))] px-2.5 py-1 font-medium'
          : 'rounded-md px-2.5 py-1 text-muted hover:text-[var(--text)]'}
        aria-pressed={active} disabled={disabled} onClick={active ? undefined : toggle}>{name}</button>;
    })}
  </div>;
}

export function TemplateOptions({ data, field, zh }: { data: MemoryState; field: string; zh: boolean }) {
  const vector = data.schema?.properties[field]?.binding === 'embedding_template';
  return (vector ? data.embedder_template_ids : data.llm_template_ids).map(o => (
    <option key={o.template_id} disabled={!o.enabled || (vector && !o.dimension)} value={o.template_id}>
      {o.template_name}
      {vector && (o.dimension
        ? zh ? `（${o.dimension} 维）` : ` (${o.dimension} dimensions)`
        : zh ? '（未填维度，请先完善模板）' : ' (set dimensions in the template first)')}
      {!o.enabled && (zh ? '（已禁用）' : ' (disabled)')}
    </option>
  ));
}

type ImportResult = MemoryImport & { confirmed?: boolean };

type Props = {
  zh: boolean;
  data: MemoryState;
  spec: MemorySpec;
  busy: boolean;
  disabled: boolean;
  parse: (content: string) => Promise<MemoryImport>;
  apply: (spec: MemorySpec, preview: boolean) => void;
  onEdit: () => void;
  reset: () => void;
};

export function MemoryNativeEditor({ zh, data, spec, busy, disabled, parse, apply, onEdit, reset }: Props) {
  const { t: translate } = useTranslation();
  const t = (cn: string, en: string) => zh ? cn : en;
  const [format, setFormat] = useState<Format>('YAML');
  const fields = data.schema?.properties ?? {};
  const [draft, setDraft] = useState(() => data.schema ? serialize(nativeConfig(spec, fields), format) : undefined);
  const text = draft ?? serialize(nativeConfig(data.schema ? spec : {}, fields), format);
  const [parsed, setResult] = useState<ImportResult>();
  const result = parsed?.schema_hash === data.schema_hash ? parsed : undefined;
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const pending = busy || loading;
  const invalid = t('请检查 YAML / JSON 语法和 memory_api 根节点。', 'Check YAML / JSON syntax and the memory_api root.');
  function pendingInput(r: ImportResult) {
    if (r.unmatched.some(k => !r.spec[k])) return 'memoryService.selectUnmatchedTemplate';
    if (r.deployment_paths.length && !r.confirmed) return 'memoryService.confirmDeploymentItems';
  }
  const required = result && pendingInput(result);

  function updateResult(next: ImportResult) {
    setError('');
    setResult(next);
  }

  function edit(content?: string) {
    onEdit();
    setDraft(content);
    setError('');
    setResult(undefined);
  }
  function reformat(next: Format) {
    try {
      const formatted = serialize(readNative(text), next);
      setFormat(next);
      setDraft(formatted);
      setError('');
    } catch { setError(invalid); }
  }
  async function processConfig(action: 'visual' | 'export' | 'preview') {
    if (!data.schema || (action === 'preview' && disabled)) return;
    setLoading(true);
    setError('');
    try {
      let checked = result;
      if (!checked && action === 'preview') {
        checked = await parse(parsePayload(text, data.schema));
        if (checked.schema_hash !== data.schema_hash) {
          setError(t('配置规范已更新，请刷新后重新预览。', 'Schema changed. Refresh and preview again.'));
          return;
        }
        setResult(checked);
      }
      const prompt = checked && pendingInput(checked);
      if (prompt) {
        if (action !== 'preview') setError(translate(prompt));
        return;
      }
      const next = checked?.spec ?? managedDraft(text, fields);
      if (action === 'export') downloadConfig(serialize(nativeConfig(next, fields), format), format);
      else apply(next, action === 'preview');
    } catch (e) {
      if (!(e instanceof ApiError)) {
        setError(action === 'preview' ? invalid : t('请先预览变更，检查原生配置并确认导入范围。',
          'Preview changes to check the native configuration and confirm the import scope.'));
      } else {
        const detail = (e.raw as { detail?: { paths?: string[]; reasons?: Record<string, string> } })?.detail;
        const message = e.code === 'UNSUPPORTED_MEMORY_CONFIG_PATHS' ? t('不支持的配置路径', 'Unsupported fields')
          : e.code === 'INVALID_MEMORY_FIELD' ? t('字段类型或取值范围错误', 'Invalid field types or ranges')
          : e.detail === 'INVALID_MEMORY_CONFIG' ? invalid : e.detail;
        const reasons: Record<string, string> = {
          custom_unmanaged: t('自定义未托管配置，请保留在部署侧', 'Keep this custom setting in the deployment'),
          conflicting_binding: t('模板与连接参数冲突', 'Conflicting template and connection'),
          conflicting_values: t('参数值冲突', 'Conflicting values'),
        };
        const paths = (detail?.paths ?? []).map(path => {
          const reason = reasons[detail?.reasons?.[path] ?? ''];
          return reason ? path + ' · ' + reason : path;
        });
        setError([message, ...paths].join('\n'));
      }
    } finally { setLoading(false); }
  }

  return <div className="flex flex-col gap-3 min-w-0">
    <fieldset disabled={pending} className="card w-full flex flex-col min-w-0 gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <select className="select !w-auto" aria-label={t('配置格式', 'Format')} value={format}
          onChange={e => reformat(e.target.value as Format)}><option>YAML</option><option>JSON</option></select>
        <label className="btn sm cursor-pointer">{t('导入文件', 'Import file')}
          <input className="sr-only" type="file" accept=".yml,.yaml,.json" onChange={async e => {
            const file = e.target.files?.[0];
            if (!file) return;
            e.target.value = '';
            setLoading(true);
            try {
              const content = await file.text();
              edit(content);
              setFormat(content.trimStart().startsWith('{') ? 'JSON' : 'YAML');
            } catch { setError(t('无法读取文件', 'Unable to read file')); }
            finally { setLoading(false); }
          }} />
        </label>
        <button type="button" className="btn sm" disabled={!data.schema}
          onClick={() => processConfig('export')}>{t('导出托管配置', 'Export managed configuration')}</button>
        <button type="button" className="btn sm" onClick={() => reformat(format)}>{t('格式化', 'Format')}</button>
        <div className="ml-auto">
          <ModeButtons zh={zh} native disabled={pending || !data.schema} toggle={() => processConfig('visual')} />
        </div>
      </div>
      <p className="text-xs text-muted">{t('导入将替换集群默认声明，未指定项沿用部署默认值。模型连接由模板提供，导出仅包含托管参数和模板标识。',
        'Import replaces cluster defaults. Omitted fields inherit deployment defaults. Export includes only managed settings and template IDs.')}</p>
      {!data.schema && <div>
        <strong>{t('现有声明（只读）', 'Current declaration (read only)')}</strong>
        <pre className="mono text-xs whitespace-pre-wrap break-all">
          {serialize(data.profiles.find(p => p.target_type === 'cluster')?.spec ?? {}, format)}
        </pre>
      </div>}
      <textarea className="textarea mono w-full" rows={16} spellCheck={false} aria-label={t('原生配置', 'Native configuration')}
        value={text} onChange={e => edit(e.target.value)} />
      {error && <p role="alert" className="text-danger text-sm whitespace-pre-wrap break-all">{error}</p>}
      {result && <div aria-live="polite" className="flex flex-col gap-2 text-sm break-words">
        {!required && <strong>{t('校验通过', 'Configuration validated')}</strong>}
        {result.restart_required_fields.length > 0 && <p>{t('需重启', 'Restart required')} · {result.restart_required_fields.join(', ')}</p>}
        {Object.entries(result.matched).map(([key, match]) => <p key={key}>
          {key} · {t('已自动关联模板', 'Matched template')} {match.template_name}</p>)}
        {result.template_paths.length > 0 && <p className="text-xs text-muted">
          {t('以下连接参数由模板提供', 'Template-managed connection settings')} · {result.template_paths.join(', ')}</p>}
        {result.blocked_credentials.length > 0 && <p>
          {t('明文密钥已拦截', 'Credentials blocked')} · {result.blocked_credentials.join(', ')}</p>}
        {result.unmatched.map(key => <div key={key} className="flex flex-wrap items-center gap-2">
          <label>{key} · {t('需关联模板', 'Select a template')}
            <select className="select !w-auto max-w-full ml-2" value={String(result.spec[key] ?? '')}
              onChange={e => updateResult({ ...result, spec: { ...result.spec, [key]: e.target.value } })}>
              <option value="">{t('请选择', 'Select')}</option>
              <TemplateOptions data={data} field={key} zh={zh} />
            </select>
          </label>
          <a className="underline" target="_blank" rel="noreferrer"
            href={fields[key]?.binding === 'model_template' ? '/manager/model-templates' : '/manager/embedding-templates'}>
            {t('创建或完善模板', 'Create or edit template')}</a>
        </div>)}
        {result.deployment_paths.length > 0 && <>
          <strong>{t('部署侧托管（本次不变更）', 'Managed by deployment (unchanged)')}</strong>
          <ul className="mono text-xs">{result.deployment_paths.map(path => <li key={path}>{path}</li>)}</ul>
          <label><input type="checkbox" checked={!!result.confirmed} onChange={e => updateResult({ ...result, confirmed: e.target.checked })} />
            {' '}{t('保留部署侧管理，仅导入业务参数', 'Keep deployment settings and import only business settings')}</label>
        </>}
      </div>}
      <div className="flex justify-end gap-2 border-t pt-4">
        <button type="button" className="btn ghost" onClick={() => { edit(); reset(); }}>
          {t('放弃修改', 'Discard changes')}</button>
        <button type="button" className="btn primary" disabled={disabled || loading || !!required}
          onClick={() => processConfig('preview')}>{t('预览变更', 'Preview changes')}</button>
      </div>
    </fieldset>
  </div>;
}
