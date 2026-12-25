import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfigRefreshCostHint } from '../../components/ConfigRefreshCostHint';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import { Switch } from '../../components/Switch';
import { useFormDirty } from '../../hooks/useFormDirty';
import { AdvancedConfigTemplateApi, ApiError } from '../../services/api';
import { toast } from '../../stores/uiStore';
import { findUnsafeTextField } from '../../utils/safeText';
import type {
  AdvancedConfigTemplate,
  AdvancedConfigTemplateCreateBody,
} from '../../types';
import {
  defaultAdvancedConfigSwitches,
  switchesFromTemplate,
  type AdvancedConfigSwitchField,
  type AdvancedConfigSwitchState,
} from './advancedConfigSwitches';

interface Props {
  open: boolean;
  template: AdvancedConfigTemplate | null;
  copyFrom?: AdvancedConfigTemplate;
  onClose: () => void;
  onSaved: (saved: AdvancedConfigTemplate) => void;
}

const FIELD_MAX_LENGTH = {
  template_name: 128,
  description: 512,
} as const;

function clipField(value: string, max: number): string {
  return value.slice(0, max);
}

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required && <span className="text-danger ml-0.5" aria-hidden="true">*</span>}
    </label>
  );
}

function SwitchRow({
  checked,
  label,
  description,
  disabled,
  onChange,
}: {
  checked: boolean;
  label: string;
  description?: string;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className={`flex items-start gap-2 text-xs ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
      <Switch
        checked={checked}
        disabled={disabled}
        aria-label={label}
        onChange={onChange}
      />
      <span className="min-w-0">
        <span className={`block ${disabled ? 'text-muted' : ''}`}>{label}</span>
        {description && <span className="mt-0.5 block text-[11px] text-muted">{description}</span>}
      </span>
    </label>
  );
}

export function AdvancedConfigModal({ open, template, copyFrom, onClose, onSaved }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const [templateName, setTemplateName] = useState('');
  const [description, setDescription] = useState('');
  const [switches, setSwitches] = useState<AdvancedConfigSwitchState>(() => defaultAdvancedConfigSwitches());
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    const source = template ?? copyFrom;
    const sourceName = clipField(source?.template_name ?? '', FIELD_MAX_LENGTH.template_name);
    const copySuffix = ' - copy';
    const nextName = !template && copyFrom
      ? `${sourceName.slice(0, FIELD_MAX_LENGTH.template_name - copySuffix.length)}${copySuffix}`
      : sourceName;
    const nextDesc = clipField(source?.description ?? '', FIELD_MAX_LENGTH.description);
    const nextSwitches = switchesFromTemplate(source);
    setTemplateName(nextName);
    setDescription(nextDesc);
    setSwitches(nextSwitches);
    markClean({ templateName: nextName, description: nextDesc, switches: nextSwitches });
  }, [open, template, copyFrom, markClean]);

  const updateSwitch = (key: AdvancedConfigSwitchField, value: boolean) => {
    setSwitches((current) => {
      if (key === 'progressive_tool_optimize' && !current.progressive_tool_enabled) return current;
      return { ...current, [key]: value };
    });
  };

  const field = (key: AdvancedConfigSwitchField) => t(`advancedConfigTemplates.fields.${key}`);
  const hint = (key: string) => t(`advancedConfigTemplates.hints.${key}`);
  const progressiveEnabled = switches.progressive_tool_enabled;

  const submit = async () => {
    if (!templateName.trim()) {
      toast('warn', t('advancedConfigTemplates.fieldRequired', { field: t('advancedConfigTemplates.templateName') }));
      return;
    }
    const unsafeField = findUnsafeTextField([
      { label: t('advancedConfigTemplates.templateName'), value: templateName },
      { label: t('advancedConfigTemplates.templateDescription'), value: description },
    ]);
    if (unsafeField) {
      toast('warn', t('advancedConfigTemplates.unsafeText', { field: unsafeField }));
      return;
    }

    const body: AdvancedConfigTemplateCreateBody = {
      template_name: templateName.trim(),
      description: description.trim() || null,
      ...switches,
      enable_kv_cache_affinity: false,
    };

    setSaving(true);
    try {
      const saved = template
        ? await AdvancedConfigTemplateApi.update(template.template_id, body)
        : await AdvancedConfigTemplateApi.create({
            ...body,
            enabled: true,
            ...(copyFrom?.data == null ? {} : { data: copyFrom.data }),
          });
      toast('success', t('success.saved'));
      onSaved(saved);
    } catch (e) {
      toast('danger', t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={template ? t('advancedConfigTemplates.edit') : t('advancedConfigTemplates.new')}
      onClose={onClose}
      dirty={isDirty({ templateName, description, switches })}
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
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div className="md:col-span-2">
            <FieldLabel required>{t('advancedConfigTemplates.templateName')}</FieldLabel>
            <LimitedTextInput
              value={templateName}
              maxLength={FIELD_MAX_LENGTH.template_name}
              onChange={setTemplateName}
            />
          </div>
          <div className="md:col-span-2">
            <FieldLabel>{t('advancedConfigTemplates.templateDescription')}</FieldLabel>
            <LimitedTextInput
              value={description}
              maxLength={FIELD_MAX_LENGTH.description}
              onChange={setDescription}
            />
          </div>
        </div>

        <section className="flex flex-col gap-3">
          <div>
            <div className="text-sm font-medium text-text-strong">{t('advancedConfigTemplates.sections.switches')}</div>
            <p className="text-[11px] text-muted mt-1">{t('advancedConfigTemplates.sections.switchesHint')}</p>
          </div>
          <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg-accent/30 p-3">
            <SwitchRow
              checked={progressiveEnabled}
              label={field('progressive_tool_enabled')}
              description={hint('progressive_tool_enabled')}
              onChange={(checked) => updateSwitch('progressive_tool_enabled', checked)}
            />
            <div className="ml-5 border-l-2 border-border pl-3">
              <SwitchRow
                checked={switches.progressive_tool_optimize}
                label={field('progressive_tool_optimize')}
                description={
                  progressiveEnabled
                    ? hint('progressive_tool_optimize')
                    : hint('progressive_tool_optimizeLocked')
                }
                disabled={!progressiveEnabled}
                onChange={(checked) => updateSwitch('progressive_tool_optimize', checked)}
              />
            </div>
          </div>
          <SwitchRow
            checked={switches.a4p_enabled}
            label={field('a4p_enabled')}
            onChange={(checked) => updateSwitch('a4p_enabled', checked)}
          />
        </section>
      </div>
      {template && <ConfigRefreshCostHint scope="template" />}
    </Modal>
  );
}
