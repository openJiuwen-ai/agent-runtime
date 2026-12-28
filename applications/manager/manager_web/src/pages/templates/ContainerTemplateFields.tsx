import { useId, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import type { ContainerTemplateForm } from '../../utils/containerTemplateForm';
import './ServiceConfigTemplateModal.css';
import './ContainerTemplateModal.css';

interface Props {
  form: ContainerTemplateForm;
  update: <K extends keyof ContainerTemplateForm>(key: K, value: ContainerTemplateForm[K]) => void;
}

type StringField = {
  [K in keyof ContainerTemplateForm]: ContainerTemplateForm[K] extends string ? K : never;
}[keyof ContainerTemplateForm];

function Field({ label, required, wide, hint, children }: {
  label: string; required?: boolean; wide?: boolean; hint?: string; children: ReactNode;
}) {
  return <div className={`runtime-template-field${wide ? ' runtime-template-field--wide' : ''}`}>
    <div className="label">{label}{required && <span className="text-danger ml-0.5" aria-hidden="true">*</span>}</div>
    {children}
    {hint && <p className="runtime-template-field__hint">{hint}</p>}
  </div>;
}

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return <section className="runtime-template-section">
    <div className="runtime-template-group-label"><h3>{title}</h3>{hint && <p>{hint}</p>}</div>
    <div className="runtime-template-grid">{children}</div>
  </section>;
}

function Disclosure({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return <details className="runtime-template-disclosure">
    <summary><span className="runtime-template-disclosure__title">{title}</span><span className="runtime-template-disclosure__meta">{hint}</span></summary>
    <div className="runtime-template-disclosure__body runtime-template-grid">{children}</div>
  </details>;
}

/** Shared new/edit fields; source configuration is mapped and preserved by containerTemplateForm. */
export function ContainerTemplateFields({ form, update }: Props) {
  const { t } = useTranslation();
  const id = useId();
  const label = (key: string) => t(`containerTemplate.${key}`);
  const optional = t('redesign.workbench.optionalTitle');
  const advanced = t('serviceConfigTemplate.advancedParameters');
  const extraHint = t('containerTemplate.useTheFullJsonToRetain');

  const text = (key: StringField, title: string, maxLength?: number, required = false, wide = false, hint?: string, placeholder?: string) => (
    <Field key={key} label={title} required={required} wide={wide} hint={hint}>
      {maxLength
        ? <LimitedTextInput ariaLabel={title} value={form[key]} maxLength={maxLength} required={required} placeholder={placeholder} onChange={value => update(key, value)} />
        : <input className="input" aria-label={title} value={form[key]} required={required} placeholder={placeholder} onChange={event => update(key, event.target.value)} />}
    </Field>
  );
  const json = (key: StringField, title: string, placeholder: string, hint?: string, wide = true) => (
    <Field key={key} label={title} wide={wide} hint={hint}>
      <textarea className="input container-template-json" aria-label={title} value={form[key]} placeholder={placeholder} spellCheck={false} onChange={event => update(key, event.target.value)} />
    </Field>
  );
  const securityProfile = (key: 'seccomp_type' | 'apparmor_type', title: string) => (
    <Field key={key} label={title}>
      <select className="select" aria-label={title} value={form[key]} onChange={event => update(key, event.target.value)}>
        <option value="">{t('containerTemplate.notSet')}</option>
        <option value="RuntimeDefault">RuntimeDefault</option>
        <option value="Unconfined">Unconfined</option>
        <option value="Localhost">Localhost</option>
        {form[key] && !['RuntimeDefault', 'Unconfined', 'Localhost'].includes(form[key]) && <option value={form[key]}>{form[key]}</option>}
      </select>
    </Field>
  );

  return <div className="container-template-fields">
    <Section title={t('serviceConfigTemplate.basicInfo')}>
      {text('template_name', label('templateName'), 128, true)}
      {text('description', label('description'), 512)}
    </Section>

    <Section title={t('containerTemplate.imageAndContainer')} hint={t('containerTemplate.defineTheContainerIdentityAndImage')}>
      {text('container_id', label('containerId'), 100, true, false, label('containerIdHint'))}
      {text('name', label('containerName'), 128, true)}
      {text('image', label('image'), 512, true, true, undefined, 'registry.example.com/agent:version')}
      <Field label={label('imagePullPolicy')}>
        <select className="select" aria-label={label('imagePullPolicy')} value={form.image_pull_policy} onChange={event => update('image_pull_policy', event.target.value)}>
          <option value="IfNotPresent">IfNotPresent</option><option value="Always">Always</option><option value="Never">Never</option>
          {form.image_pull_policy && !['IfNotPresent', 'Always', 'Never'].includes(form.image_pull_policy) && <option value={form.image_pull_policy}>{form.image_pull_policy}</option>}
        </select>
      </Field>
    </Section>

    <Disclosure title={t('containerTemplate.startupAndEnvironment')} hint={optional}>
      {json('command_json', t('containerTemplate.startupCommand'), '["python", "-m", "app"]', t('containerTemplate.aJsonStringArrayLeaveEmpty'), false)}
      {json('args_json', t('containerTemplate.startupArguments'), '["--port", "8080"]', t('containerTemplate.aJsonStringArrayPassedIn'), false)}
      <Field label={label('restartPolicy')} hint={label('restartPolicyHint')}>
        <select className="select" aria-label={label('restartPolicy')} value={form.restart_policy} onChange={event => update('restart_policy', event.target.value as ContainerTemplateForm['restart_policy'])}>
          <option value="Always">Always</option>
          <option value="OnFailure">OnFailure</option>
          <option value="Never">Never</option>
        </select>
      </Field>
      {json('ports_json', label('ports'), '[{"name":"sse","containerPort":8766}]', label('portsHint'))}
      {json('env_text', t('containerTemplate.field.env'), 'KEY=value', t('containerTemplate.useKeyValuePerLineOr'))}
      {json('env_from_json', label('envFrom'), '[{"secretRef":{"name":"deployment-secret"}}]')}
    </Disclosure>

    <Disclosure title={t('containerTemplate.resourcesAndStorage')} hint={optional}>
      {text('cpu_request', label('cpuRequest'), undefined, false, false, undefined, '100m')}
      {text('memory_request', label('memoryRequest'), undefined, false, false, undefined, '256Mi')}
      {text('cpu_limit', label('cpuLimit'), undefined, false, false, undefined, '2')}
      {text('memory_limit', label('memoryLimit'), undefined, false, false, undefined, '2Gi')}
      {json('volume_mounts_json', label('volumeMounts'), '[{"name":"data","mountPath":"/data"}]', t('containerTemplate.mountNamesMustMatchVolumesIn'))}
      <details className="runtime-template-disclosure runtime-template-disclosure--nested runtime-template-field--wide">
        <summary><span className="runtime-template-disclosure__title">{t('containerTemplate.additionalResourceFields')}</span><span className="runtime-template-disclosure__meta">JSON</span></summary>
        <div className="runtime-template-disclosure__body">{json('resource_extra_json', t('containerTemplate.fullResourceConfigurationJsonObject'), '{}', extraHint)}</div>
      </details>
    </Disclosure>

    <Disclosure title={t('containerTemplate.securitySettings')} hint={advanced}>
      {(['run_as_user', 'run_as_group'] as const).map((key, index) => <Field key={key} label={label(index ? 'runAsGroup' : 'runAsUser')}>
        <input className="input" aria-label={label(index ? 'runAsGroup' : 'runAsUser')} type="number" min={0} max={2147483647} value={form[key]} onChange={event => update(key, event.target.value)} />
      </Field>)}
      {text('capabilities_add', label('capabilitiesAdd'), undefined, false, true, undefined, 'SYS_ADMIN, NET_ADMIN')}
      {securityProfile('seccomp_type', label('seccompType'))}
      {securityProfile('apparmor_type', label('apparmorType'))}
      <div className="runtime-template-field runtime-template-field--wide">
        <label className="container-template-check" htmlFor={`${id}-privileged`}><input id={`${id}-privileged`} type="checkbox" checked={form.privileged} onChange={event => update('privileged', event.target.checked)} />{label('privileged')}</label>
      </div>
      <details className="runtime-template-disclosure runtime-template-disclosure--nested runtime-template-field--wide">
        <summary><span className="runtime-template-disclosure__title">{t('containerTemplate.additionalSecurityFields')}</span><span className="runtime-template-disclosure__meta">JSON</span></summary>
        <div className="runtime-template-disclosure__body">{json('security_extra_json', t('containerTemplate.fullSecurityConfigurationJsonObject'), '{}', extraHint)}</div>
      </details>
    </Disclosure>

    <Disclosure title={t('containerTemplate.field.readinessProbe')} hint={form.probe_enabled ? t('redesign.workbench.configured') : optional}>
      <div className="runtime-template-field runtime-template-field--wide">
        <label className="container-template-check" htmlFor={`${id}-probe`}><input id={`${id}-probe`} type="checkbox" checked={form.probe_enabled} onChange={event => update('probe_enabled', event.target.checked)} />{t('containerTemplate.configureAReadinessProbe')}</label>
        <p className="runtime-template-field__hint">{t('containerTemplate.determinesWhenTheContainerCanAccept')}</p>
      </div>
      {form.probe_enabled && <>
        <Field label={label('probeType')}>
          <select className="select" aria-label={label('probeType')} value={form.probe_type} onChange={event => update('probe_type', event.target.value as ContainerTemplateForm['probe_type'])}>
            <option value="httpGet">HTTP</option><option value="tcpSocket">TCP</option><option value="custom">{t('containerTemplate.customExecGrpc')}</option>
          </select>
        </Field>
        {form.probe_type !== 'custom' && text('probe_port', label('probePort'), undefined, false, false, t('containerTemplate.useAPortNumberOrA'), '8080')}
        {form.probe_type === 'httpGet' && text('probe_path', label('healthPath'), undefined, false, true, undefined, '/health')}
        {([
          ['readiness_initial_delay', 'readinessInitialDelay', 0],
          ['readiness_period', 'readinessPeriod', 1],
          ['readiness_timeout', 'probeTimeout', 1],
        ] as const).map(([key, title, min]) => <Field key={key} label={label(title)}>
          <input className="input" aria-label={label(title)} type="number" min={min} max={2147483647} value={form[key]} onChange={event => update(key, Number(event.target.value))} />
        </Field>)}
        <details className="runtime-template-disclosure runtime-template-disclosure--nested runtime-template-field--wide" open={form.probe_type === 'custom' || undefined}>
          <summary><span className="runtime-template-disclosure__title">{t('containerTemplate.additionalProbeFields')}</span><span className="runtime-template-disclosure__meta">JSON</span></summary>
          <div className="runtime-template-disclosure__body">{json('probe_extra_json', t('containerTemplate.fullProbeConfigurationJsonObject'), '{"exec":{"command":["check-ready"]}}', form.probe_type === 'custom' ? t('containerTemplate.enterAnExecOrGrpcProbe') : extraHint)}</div>
        </details>
      </>}
    </Disclosure>
  </div>;
}
