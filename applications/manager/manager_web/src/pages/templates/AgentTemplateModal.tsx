import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfigRefreshCostHint } from '../../components/ConfigRefreshCostHint';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { useEditorPresentation } from '../../components/InlineEditorContext';
import { Switch } from '../../components/Switch';
import { AgentSlashCommandSelect } from '../../components/AgentSlashCommandSelect';
import { TemplateRefEditor } from '../../components/TemplateRefEditor';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import { JsonField } from '../../components/JsonField';
import { useFormDirty } from '../../hooks/useFormDirty';
import { AgentTemplate, AgentTemplateApi, ApiError, SourceConfigTemplateApi } from '../../services/api';
import { toast } from '../../stores/uiStore';
import { bumpGuideRevision } from '../../stores/guideStore';
import { jsonContentForValidation } from '../../utils/jsonExample';
import {
  findSingleValueTemplateRefViolation,
  normalizeTemplateRefFromApi,
  type TemplateRefMap,
} from '../../utils/templateRef';
import {
  applyAgentSlashCommands,
  readAgentSlashCommands,
  type AgentSlashCommandSelection,
} from '../../utils/agentSlashCommands';
import {
  isReferencedTemplateMissing,
  referencedTemplateMessage,
} from '../../utils/referencedTemplate';

interface Props {
  open: boolean;
  template: AgentTemplate | null;
  copyFrom?: AgentTemplate;
  onClose: () => void;
  onSaved: (saved: AgentTemplate) => void;
}

const FIELD_MAX_LENGTH = {
  template_name: 128,
  description: 512,
} as const;

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required && <span className="text-danger ml-0.5" aria-hidden="true">*</span>}
    </label>
  );
}

interface FormState {
  template_name: string;
  description: string;
  template_ref: TemplateRefMap;
  custom_config_json: string;
  upload_local_skill: boolean;
  upload_local_expert: boolean;
  allow_skill_publish: boolean;
  allow_custom_connector: boolean;
  slash_commands: AgentSlashCommandSelection;
}

const empty: FormState = {
  template_name: '',
  description: '',
  template_ref: {},
  custom_config_json: '',
  upload_local_skill: false,
  upload_local_expert: false,
  allow_skill_publish: false,
  allow_custom_connector: false,
  slash_commands: {},
};

const BUILTIN_SKILL_SOURCE_ID = 'swarmskillhub';

async function loadBuiltinSkillSourceTemplateId(): Promise<string | null> {
  try {
    const page = await SourceConfigTemplateApi.list({
      page: 1,
      page_size: 200,
      enabled: true,
      kind: 'skill',
    });
    const match = (page.items ?? []).find((row) => {
      const sourceId = row.source_entry?.source_id;
      return typeof sourceId === 'string' && sourceId.trim() === BUILTIN_SKILL_SOURCE_ID;
    });
    return match?.template_id ?? null;
  } catch {
    return null;
  }
}

function customConfigText(data: AgentTemplate['data']): string {
  const value = data?.custom_config;
  return value === undefined ? '' : JSON.stringify(value, null, 2);
}

function parseCustomConfig(text: string): {
  value: Record<string, unknown>[];
  error: 'json' | 'objectArray' | null;
} {
  const content = jsonContentForValidation(text);
  if (!content) return { value: [], error: null };
  try {
    const value: unknown = JSON.parse(content);
    if (!Array.isArray(value) || value.some((item) => (
      item === null || typeof item !== 'object' || Array.isArray(item)
    ))) {
      return { value: [], error: 'objectArray' };
    }
    return { value, error: null };
  } catch {
    return { value: [], error: 'json' };
  }
}

export function AgentTemplateModal({ open, template, copyFrom, onClose, onSaved }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const [form, setForm] = useState<FormState>(empty);
  const [saving, setSaving] = useState(false);
  const [refRefresh, setRefRefresh] = useState(0);
  const presentation = useEditorPresentation();
  const sourceTemplate = template ?? copyFrom;
  const currentTemplate = template;
  const busy = saving;

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const apply = (next: FormState) => {
      if (cancelled) return;
      setForm(next);
      markClean(next);
    };
    if (sourceTemplate) {
      const next: FormState = {
        template_name: sourceTemplate.template_name.slice(0, FIELD_MAX_LENGTH.template_name),
        description: (sourceTemplate.description ?? '').slice(0, FIELD_MAX_LENGTH.description),
        template_ref: normalizeTemplateRefFromApi(sourceTemplate.template_ref),
        custom_config_json: customConfigText(sourceTemplate.data),
        upload_local_skill: sourceTemplate.data?.upload_local_skill === true,
        upload_local_expert: sourceTemplate.data?.upload_local_expert === true,
        allow_skill_publish: sourceTemplate.data?.allow_skill_publish === true,
        allow_custom_connector: sourceTemplate.data?.allow_custom_connector === true,
        slash_commands: readAgentSlashCommands(sourceTemplate.data),
      };
      if (!template && copyFrom) next.template_name = `${next.template_name.slice(0, 117)} - copy`;
      apply(next);
      return () => {
        cancelled = true;
      };
    }
    apply(empty);
    void loadBuiltinSkillSourceTemplateId().then((sourceTemplateId) => {
      if (!sourceTemplateId || cancelled) return;
      setForm((current) => {
        if ((current.template_ref.source_config ?? []).length > 0) {
          return current;
        }
        const untouched = (
          !current.template_name
          && !current.description
          && Object.keys(current.template_ref).length === 0
        );
        const next = {
          ...current,
          template_ref: {
            ...current.template_ref,
            source_config: [sourceTemplateId],
          },
        };
        if (untouched) markClean(next);
        return next;
      });
    });
    return () => {
      cancelled = true;
    };
  }, [open, template, copyFrom, sourceTemplate, markClean]);

  const update = <K extends keyof FormState>(k: K, v: FormState[K]) =>
    setForm((s) => ({ ...s, [k]: v }));

  const customConfig = parseCustomConfig(form.custom_config_json);
  const templateBody = () => {
    if (customConfig.error) {
      toast('warn', t('agentTemplate.customConfigInvalid'));
      return;
    }
    if (!form.template_name.trim()) {
      toast('warn', t('agentTemplate.fieldRequired', { field: t('agentTemplate.templateName') }));
      return;
    }
    const defaultModelRefs = form.template_ref.default_model;
    if (!defaultModelRefs?.length || defaultModelRefs.every((ref) => !ref.trim())) {
      toast('warn', t('agentTemplate.fieldRequired', {
        field: t('policies.templateRef.slots.default_model', { defaultValue: 'default_model' }),
      }));
      return;
    }
    const singleValueViolation = findSingleValueTemplateRefViolation(form.template_ref);
    if (singleValueViolation) {
      toast('warn', t('policies.templateRef.singleValueOnly', {
        slot: t(`policies.templateRef.slots.${singleValueViolation}`, {
          defaultValue: singleValueViolation,
        }),
      }));
      return;
    }

    const nextData: Record<string, unknown> = {
      ...(sourceTemplate?.data ?? {}),
    };
    if (form.custom_config_json !== customConfigText(sourceTemplate?.data ?? null)) {
      nextData.custom_config = customConfig.value;
    }
    nextData.upload_local_skill = form.upload_local_skill;
    nextData.upload_local_expert = form.upload_local_expert;
    nextData.allow_skill_publish = form.allow_skill_publish;
    nextData.allow_custom_connector = form.allow_custom_connector;

    return {
      template_name: form.template_name.trim(),
      description: form.description.trim() || null,
      template_ref: form.template_ref,
      data: applyAgentSlashCommands(nextData, form.slash_commands),
    };
  };

  const submit = async () => {
    if (busy) return;
    const body = templateBody();
    if (!body) return;
    setSaving(true);
    try {
      const saved = currentTemplate
        ? await AgentTemplateApi.update(currentTemplate.template_id, body)
        : await AgentTemplateApi.create(body);
      toast('success', t('success.saved'));
      bumpGuideRevision();
      markClean(form);
      onSaved(saved);
    } catch (e) {
      if (isReferencedTemplateMissing(e)) setRefRefresh((value) => value + 1);
      toast(
        'danger',
        referencedTemplateMessage(e, t)
          ?? t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={currentTemplate ? t('agentTemplate.edit') : t('agentTemplate.new')}
      onClose={() => { if (!busy) onClose(); }}
      dirty={isDirty(form)}
      size="lg"
      footer={
        <>
          <ModalCancelButton />
          <button className="btn primary" onClick={() => void submit()} disabled={busy || customConfig.error !== null}>
            {saving ? t('common.loading') : t('common.save')}
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="md:col-span-2">
          <FieldLabel required>{t('agentTemplate.templateName')}</FieldLabel>
          <LimitedTextInput
            value={form.template_name}
            maxLength={FIELD_MAX_LENGTH.template_name}
            onChange={(v) => update('template_name', v)}
          />
        </div>
        <div className="md:col-span-2">
          <FieldLabel>{t('agentTemplate.templateDescription')}</FieldLabel>
          <LimitedTextInput
            value={form.description}
            maxLength={FIELD_MAX_LENGTH.description}
            onChange={(v) => update('description', v)}
          />
        </div>
        <div className="md:col-span-2 min-w-0">
          <TemplateRefEditor
            key={template?.template_id ?? 'new'}
            refreshNonce={refRefresh}
            resourceLinksInNewTab
            collapseOptional
            expandOptional={presentation.readOnly || !!customConfig.error}
            label={t('agentTemplate.templateRef')}
            hint={t('agentTemplate.templateRefHint')}
            requiredSlots={['default_model']}
            value={form.template_ref}
            onChange={(v) => update('template_ref', v)}
            optionalSelectedCount={
              (form.upload_local_skill ? 1 : 0)
              + (form.upload_local_expert ? 1 : 0)
              + (form.allow_skill_publish ? 1 : 0)
              + (form.allow_custom_connector ? 1 : 0)
              + Object.keys(form.slash_commands).length
            }
            optionalContent={(
              <>
                <section className="agent-capability-card" data-testid="agent-template-upload-local-skill">
                  <div className="flex items-center justify-between gap-4">
                    <div className="agent-capability-card__heading">
                      <strong>{t('agentTemplate.uploadLocalSkill')}</strong>
                      <p>{t('agentTemplate.uploadLocalSkillHint')}</p>
                    </div>
                    <Switch
                      checked={form.upload_local_skill}
                      onChange={(value) => update('upload_local_skill', value)}
                      disabled={busy}
                      aria-label={t('agentTemplate.uploadLocalSkill')}
                    />
                  </div>
                </section>
                <section className="agent-capability-card" data-testid="agent-template-upload-local-expert">
                  <div className="flex items-center justify-between gap-4">
                    <div className="agent-capability-card__heading">
                      <strong>{t('agentTemplate.uploadLocalExpert')}</strong>
                      <p>{t('agentTemplate.uploadLocalExpertHint')}</p>
                    </div>
                    <Switch
                      checked={form.upload_local_expert}
                      onChange={(value) => update('upload_local_expert', value)}
                      disabled={busy}
                      aria-label={t('agentTemplate.uploadLocalExpert')}
                    />
                  </div>
                </section>
                <section className="agent-capability-card" data-testid="agent-template-allow-skill-publish">
                  <div className="flex items-center justify-between gap-4">
                    <div className="agent-capability-card__heading">
                      <strong>{t('agentTemplate.allowSkillPublish')}</strong>
                      <p>{t('agentTemplate.allowSkillPublishHint')}</p>
                    </div>
                    <Switch
                      checked={form.allow_skill_publish}
                      onChange={(value) => update('allow_skill_publish', value)}
                      disabled={busy}
                      aria-label={t('agentTemplate.allowSkillPublish')}
                    />
                  </div>
                </section>
                <section className="agent-capability-card" data-testid="agent-template-allow-custom-connector">
                  <div className="flex items-center justify-between gap-4">
                    <div className="agent-capability-card__heading">
                      <strong>{t('agentTemplate.allowCustomConnector')}</strong>
                      <p>{t('agentTemplate.allowCustomConnectorHint')}</p>
                    </div>
                    <Switch
                      checked={form.allow_custom_connector}
                      onChange={(value) => update('allow_custom_connector', value)}
                      disabled={busy}
                      aria-label={t('agentTemplate.allowCustomConnector')}
                    />
                  </div>
                </section>
                <section className="agent-capability-card" data-testid="agent-template-slash-commands">
                  <div className="agent-capability-card__heading">
                    <strong>{t('agentTemplate.slashCommands')}</strong>
                    <p>{t('agentTemplate.slashCommandsHint')}</p>
                  </div>
                  <AgentSlashCommandSelect
                    label={t('agentTemplate.slashCommands')}
                    value={form.slash_commands}
                    onChange={(value) => update('slash_commands', value)}
                    disabled={busy}
                  />
                </section>
              </>
            )}
          />
        </div>
        <div className="md:col-span-2" data-testid="agent-template-custom-config">
          <JsonField
            label={t('agentTemplate.customConfig')}
            value={form.custom_config_json}
            onChange={(value) => update('custom_config_json', value)}
            placeholder={'[\n  {\n    "xxx": "yyy",\n    "xxxz": "asdasd"\n  }\n]'}
            rows={7}
            readOnly={busy}
          />
          <p className="text-[11px] text-muted mt-1">{t('agentTemplate.customConfigHint')}</p>
          {customConfig.error === 'objectArray' && (
            <div className="text-[11px] text-danger mt-1" role="alert">
              {t('agentTemplate.customConfigInvalid')}
            </div>
          )}
        </div>
      </div>
      {currentTemplate && <ConfigRefreshCostHint scope="template" />}
    </Modal>
  );
}
