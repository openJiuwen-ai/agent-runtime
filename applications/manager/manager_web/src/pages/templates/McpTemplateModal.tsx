import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfigRefreshCostHint } from '../../components/ConfigRefreshCostHint';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { useFormDirty } from '../../hooks/useFormDirty';
import { ApiError, McpTemplateApi } from '../../services/api';
import { toast } from '../../stores/uiStore';
import type {
  McpEntry,
  McpRemoteTransport,
  McpTemplate,
  McpTemplateCreateBody,
  McpTemplateUpdateBody,
} from '../../types';
import { findUnsafeTextField } from '../../utils/safeText';
import { isValidHttpUrl } from '../../utils/url';
import { customConfigFromMcpEntry, parseMcpCustomConfig } from './mcpTemplateCustomConfig';
import {
  headerRowsFromRecord,
  headersRecordFromEntry,
  headersRecordFromRows,
  newHeaderRow,
  parseMcpServersPaste,
  type HeaderRow,
} from './mcpTemplateForm';

interface Props {
  open: boolean;
  template: McpTemplate | null;
  copyFrom?: McpTemplate;
  onClose: () => void;
  onSaved: (saved: McpTemplate) => void;
}

const FIELD_MAX_LENGTH = {
  template_name: 128,
  description: 512,
  mcp_name: 128,
  url: 2048,
} as const;

/** 界面不配 transport；新建默认 streamable-http，编辑/复制保留库内原值。 */
const DEFAULT_TRANSPORT: McpRemoteTransport = 'streamable-http';

const JSON_PASTE_PLACEHOLDER = `// 示例:
// {
//   "mcpServers": {
//     "example-server": {
//       "type": "streamable-http",
//       "url": "https://mcp.example.com/mcp",
//       "headers": {
//         "Authorization": "Bearer xxx"
//       }
//     }
//   }
// }`;

interface FormState {
  template_name: string;
  description: string;
  mcp_name: string;
  url: string;
  headerRows: HeaderRow[];
}

const empty = (): FormState => ({
  template_name: '',
  description: '',
  mcp_name: '',
  url: '',
  headerRows: [newHeaderRow()],
});

/** 脏检查忽略行 id，避免仅重建行 id 误判为已改。 */
function dirtySnapshot(form: FormState) {
  return {
    template_name: form.template_name,
    description: form.description,
    mcp_name: form.mcp_name,
    url: form.url,
    headers: form.headerRows.map(({ key, value }) => ({ key, value })),
  };
}

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required ? <span className="text-danger ml-0.5" aria-hidden>*</span> : null}
    </label>
  );
}

function SectionTitle({ children }: { children: ReactNode }) {
  return (
    <div className="md:col-span-2 pt-1 text-xs font-semibold tracking-wide text-muted">
      {children}
    </div>
  );
}

function preservedTransportFromEntry(
  entry: McpEntry | null | undefined,
): McpRemoteTransport | undefined {
  const raw = String(entry?.transport ?? '').trim().toLowerCase();
  if (!raw) return undefined;
  if (raw === 'streamable_http' || raw === 'streamable-http') return 'streamable-http';
  if (raw === 'sse' || raw === 'http') return raw;
  return undefined;
}

function preservedTimeoutFromEntry(entry: McpEntry | null | undefined): number | undefined {
  if (entry?.timeout_s == null) return undefined;
  const timeout = Number(entry.timeout_s);
  return Number.isFinite(timeout) && timeout > 0 ? timeout : undefined;
}

function buildMcpEntry(
  form: FormState,
  headers: Record<string, string> | null,
  custom: Record<string, unknown>,
  transport: McpRemoteTransport,
  preservedTimeout?: number,
): McpEntry {
  const entry: McpEntry = {
    ...custom,
    name: form.mcp_name.trim(),
    transport,
    url: form.url.trim(),
  };
  if (headers && Object.keys(headers).length > 0) {
    entry.headers = headers;
  }
  // 界面不再编辑超时；编辑时保留库里已有 timeout_s，避免误清空。
  if (preservedTimeout != null) {
    entry.timeout_s = preservedTimeout;
  }
  return entry;
}

export function McpTemplateModal({ open, template, copyFrom, onClose, onSaved }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const [form, setForm] = useState<FormState>(empty);
  const [jsonPaste, setJsonPaste] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    const sourceTemplate = template ?? copyFrom;
    const next: FormState = sourceTemplate
      ? {
          template_name: sourceTemplate.template_name,
          description: sourceTemplate.description ?? '',
          mcp_name: String(sourceTemplate.mcp_entry?.name ?? ''),
          url: String(sourceTemplate.mcp_entry?.url ?? ''),
          headerRows: headerRowsFromRecord(
            headersRecordFromEntry(sourceTemplate.mcp_entry ?? { name: '', transport: '', url: '' }),
          ),
        }
      : empty();
    if (!template && copyFrom) next.template_name = `${next.template_name.slice(0, 117)} - copy`;
    setForm(next);
    setJsonPaste('');
    markClean(dirtySnapshot(next));
  }, [open, template, copyFrom, markClean]);

  const update = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const updateHeaderRows = (rows: HeaderRow[]) => {
    update('headerRows', rows.length > 0 ? rows : [newHeaderRow()]);
  };

  const handleJsonPasteChange = (value: string) => {
    setJsonPaste(value);
    const parsed = parseMcpServersPaste(value);
    if (!parsed) return;
    setForm((current) => ({
      ...current,
      mcp_name: parsed.name
        ? parsed.name.slice(0, FIELD_MAX_LENGTH.mcp_name)
        : current.mcp_name,
      url: parsed.url !== undefined ? parsed.url.slice(0, FIELD_MAX_LENGTH.url) : current.url,
      headerRows:
        parsed.headers !== undefined
          ? headerRowsFromRecord(parsed.headers)
          : current.headerRows,
    }));
  };

  const submit = async () => {
    const required = [
      ['templateName', form.template_name],
      ['mcpName', form.mcp_name],
      ['url', form.url],
    ] as const;
    const missing = required.find(([, value]) => !value.trim());
    if (missing) {
      toast(
        'warn',
        t('mcpTemplate.fieldRequired', { field: t(`mcpTemplate.${missing[0]}`) }),
      );
      return;
    }
    if (!isValidHttpUrl(form.url)) {
      toast('warn', t('mcpTemplate.urlInvalid'));
      return;
    }
    const unsafeField = findUnsafeTextField([
      { label: t('mcpTemplate.templateName'), value: form.template_name },
      { label: t('mcpTemplate.templateDescription'), value: form.description },
      { label: t('mcpTemplate.mcpName'), value: form.mcp_name },
    ]);
    if (unsafeField) {
      toast('warn', t('mcpTemplate.unsafeText', { field: unsafeField }));
      return;
    }

    // 界面不再编辑自定义配置 / 超时 / transport；编辑/复制时保留库里已有值，避免误改。
    const preservedEntry = (template ?? copyFrom)?.mcp_entry;
    const preservedCustom = preservedEntry
      ? (parseMcpCustomConfig(customConfigFromMcpEntry(preservedEntry)) ?? {})
      : {};
    const preservedTimeout = preservedTimeoutFromEntry(preservedEntry);
    const transport = preservedTransportFromEntry(preservedEntry) ?? DEFAULT_TRANSPORT;

    const body: McpTemplateCreateBody | McpTemplateUpdateBody = {
      template_name: form.template_name.trim(),
      description: form.description.trim() || null,
      mcp_entry: {
        ...(!template && copyFrom?.mcp_entry.enabled !== undefined ? { enabled: copyFrom.mcp_entry.enabled } : {}),
        ...buildMcpEntry(
          form,
          headersRecordFromRows(form.headerRows),
          preservedCustom,
          transport,
          preservedTimeout,
        ),
      },
    };

    setSaving(true);
    try {
      const saved = template
        ? await McpTemplateApi.update(template.template_id, body)
        : await McpTemplateApi.create({ data: copyFrom?.data, ...body, enabled: true } as McpTemplateCreateBody);
      toast('success', t('success.saved'));
      onSaved(saved);
    } catch (error) {
      toast(
        'danger',
        t('errors.saveFailed', {
          detail: error instanceof ApiError ? error.detail : (error as Error).message,
        }),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={template ? t('mcpTemplate.edit') : t('mcpTemplate.new')}
      onClose={onClose}
      dirty={isDirty(dirtySnapshot(form))}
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
        <SectionTitle>{t('mcpTemplate.sectionBasic')}</SectionTitle>
        <div className="md:col-span-2">
          <FieldLabel required>{t('mcpTemplate.templateName')}</FieldLabel>
          <LimitedTextInput
            value={form.template_name}
            maxLength={FIELD_MAX_LENGTH.template_name}
            onChange={(value) => update('template_name', value)}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('mcpTemplate.templateDescription')}</FieldLabel>
          <LimitedTextInput
            value={form.description}
            maxLength={FIELD_MAX_LENGTH.description}
            onChange={(value) => update('description', value)}
          />
        </div>

        <div className="md:col-span-2">
          <FieldLabel required>{t('mcpTemplate.mcpName')}</FieldLabel>
          <LimitedTextInput
            value={form.mcp_name}
            maxLength={FIELD_MAX_LENGTH.mcp_name}
            onChange={(value) => update('mcp_name', value)}
            placeholder={t('mcpTemplate.mcpNameHint')}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel required>{t('mcpTemplate.url')}</FieldLabel>
          <LimitedTextInput
            value={form.url}
            maxLength={FIELD_MAX_LENGTH.url}
            onChange={(value) => update('url', value)}
            placeholder={t('mcpTemplate.urlHint')}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('mcpTemplate.headers')}</FieldLabel>
          <p className="mb-2 text-xs text-muted">{t('mcpTemplate.headersHint')}</p>
          <div className="flex flex-col gap-2">
            {form.headerRows.map((row) => (
              <div key={row.id} className="flex items-center gap-2">
                <input
                  className="input min-w-0 flex-1"
                  value={row.key}
                  placeholder={t('mcpTemplate.headerKey')}
                  onChange={(event) =>
                    updateHeaderRows(
                      form.headerRows.map((item) =>
                        item.id === row.id ? { ...item, key: event.target.value } : item,
                      ),
                    )
                  }
                />
                <input
                  className="input min-w-0 flex-1"
                  value={row.value}
                  placeholder={t('mcpTemplate.headerValue')}
                  onChange={(event) =>
                    updateHeaderRows(
                      form.headerRows.map((item) =>
                        item.id === row.id ? { ...item, value: event.target.value } : item,
                      ),
                    )
                  }
                />
                <button
                  type="button"
                  className="btn sm"
                  aria-label={t('mcpTemplate.removeHeaderRow')}
                  onClick={() =>
                    updateHeaderRows(form.headerRows.filter((item) => item.id !== row.id))
                  }
                >
                  −
                </button>
                <button
                  type="button"
                  className="btn sm"
                  aria-label={t('mcpTemplate.addHeaderRow')}
                  onClick={() => updateHeaderRows([...form.headerRows, newHeaderRow()])}
                >
                  +
                </button>
              </div>
            ))}
          </div>
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('mcpTemplate.addJson')}</FieldLabel>
          <p className="mb-2 text-xs text-muted">{t('mcpTemplate.addJsonHint')}</p>
          <textarea
            className="input font-mono text-xs"
            value={jsonPaste}
            onChange={(event) => handleJsonPasteChange(event.target.value)}
            placeholder={JSON_PASTE_PLACEHOLDER}
            rows={8}
          />
        </div>
      </div>
      {template ? <ConfigRefreshCostHint scope="template" /> : null}
    </Modal>
  );
}
