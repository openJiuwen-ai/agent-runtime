import { useTranslation } from 'react-i18next';
import { useRouter } from '../../router';
import { DeploymentTaskForm } from './DeploymentTaskForm';
import '../ConfigurationWizardPage.css';

/** 发起任务后进入详情页跟进执行进度。 */
export function CreateDeploymentPage() {
  const { t } = useTranslation();
  const { navigate } = useRouter();
  const leave = () => void navigate('/deployments');

  const flow = [
    [t('deployments.submitTask'), t('deployments.confirmTheNamespaceAndTaskParameters')],
    [t('deployments.runInBackground'), t('deployments.trackProgressAndLogsInThe')],
    [t('deployments.reviewResult'), t('deployments.reviewTheTaskStatusAndOutcome')],
  ];

  return <DeploymentTaskForm
    onCreated={(deploymentId) => void navigate(`/deployments/${deploymentId}`)}
    onLeave={leave}
    renderLayout={({ notice, form, saving, toolVersion }) => (
      <div className="wizard-workspace">
        <div className="page-header page-hero wizard-header">
          <div>
            <div className="cluster-workspace-header__identity">
              <button
                type="button"
                className="btn ghost sm shrink-0"
                disabled={saving}
                onClick={leave}
                aria-label={t('deployments.title')}
                title={t('deployments.title')}
              >
                ←
              </button>
              <h1 className="page-title min-w-0">{t('deployments.newDeploymentTask')}</h1>
            </div>
            <p className="page-subtitle pl-3">{t('deployments.deployOrRemoveServicesInA')}</p>
          </div>
          <div className="cluster-create-header-actions">
            <span className="tag">{t('deployments.step1SubmitTask')}</span>
          </div>
        </div>

        {notice}

        <div className="wizard-layout">
          <aside className="card wizard-steps">
            <h2 className="text-sm font-semibold">{t('deployments.taskFlow')}</h2>
            <ol className="mt-3 flex flex-col gap-1" aria-label={t('deployments.taskFlow')}>
              {flow.map(([title, description], index) => <li key={title} className={'wizard-step ' + (index === 0 ? 'current' : '')} aria-current={index === 0 ? 'step' : undefined}><span className="wizard-step__num">{index + 1}</span><span><strong>{title}</strong><small>{description}</small></span></li>)}
            </ol>
            {toolVersion && <p className="mt-4 text-xs text-muted">{t('deployments.deployToolVersion')} · <span className="mono">{toolVersion}</span></p>}
          </aside>
          <main className="wizard-main">
            {form}
          </main>
        </div>
      </div>
    )}
  />;
}
