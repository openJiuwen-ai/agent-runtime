/** 实例访问面板复用的「添加到实例」选择器。 */
import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal, ModalCancelButton } from '../../../components/Modal';
import { DateTimePicker } from '../../../components/DateTimePicker';
import { HintTooltip } from '../../../components/HintTooltip';
import { useRouter } from '../../../router';
import { useFormDirty } from '../../../hooks/useFormDirty';
import { ApiError } from '../../../services/api';
import { toast } from '../../../stores/uiStore';
import { type AdmissionDraft, emptyAdmissionDraft } from '../../../utils/admissionNavigation';
import './instanceBinding.css';

export interface Candidate { id: string; label: string; sub?: string }

export type AddToInstanceConfirmPayload = {
  ids: string[];
  expires_at: string | null;
  login_policy: 'allow' | 'deny';
};

/** 通用"添加到实例"选择器：候选（已排除在册者）搜索 + 多选 + 可选过期时间/登录权限 → onConfirm。 */
export function AddToInstanceModal({
  title, candidates, onConfirm, onClose, showExpiresAt = false, manageLink, initialDraft = emptyAdmissionDraft,
  subjectKind, directoryCount, loading = false, error, onReload,
}: {
  title: string;
  candidates: Candidate[];
  subjectKind: 'users' | 'orgs';
  directoryCount: number;
  loading?: boolean;
  error?: string | null;
  onReload?: () => void;
  onConfirm: (payload: AddToInstanceConfirmPayload) => Promise<void>;
  onClose: () => void;
  showExpiresAt?: boolean;
  /** 目录跳转前保存未完成的准入选择，返回后继续添加。 */
  manageLink?: { page: string; to: string; onPrepare?: (draft: AdmissionDraft) => void };
  initialDraft?: AdmissionDraft;
}) {
  const { t } = useTranslation();
  const { navigate } = useRouter();
  const subject = subjectKind === 'orgs' ? t('instanceBinding.organizations') : t('instanceBinding.users');
  const { markClean, isDirty } = useFormDirty(true);
  const [sel, setSel] = useState<Set<string>>(() => new Set(initialDraft.ids));
  const [q, setQ] = useState('');
  const [expiresAt, setExpiresAt] = useState(initialDraft.expiresAt);
  const [loginPolicy, setLoginPolicy] = useState<'allow' | 'deny'>(initialDraft.loginPolicy);
  const [busy, setBusy] = useState(false);
  const filtered = useMemo(() => {
    const kw = q.trim().toLowerCase();
    return kw ? candidates.filter((c) => c.label.toLowerCase().includes(kw) || c.id.toLowerCase().includes(kw)) : candidates;
  }, [candidates, q]);
  const selectedIds = candidates.filter(candidate => sel.has(candidate.id)).map(candidate => candidate.id);
  const canSelect = !loading && !error && candidates.length > 0;
  const openDirectory = () => {
    if (!manageLink) return;
    if (manageLink.onPrepare) manageLink.onPrepare(draft); else onClose();
    navigate(manageLink.to);
  };

  useEffect(() => {
    markClean({ ids: [] as string[], expiresAt: '', loginPolicy: 'allow' as const });
  }, [markClean]);

  const draft = {
    ids: [...sel].sort(),
    expiresAt,
    loginPolicy,
  };

  function toggle(id: string) {
    setSel((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  async function submit() {
    if (busy || !canSelect || selectedIds.length === 0) return;
    setBusy(true);
    try {
      await onConfirm({
        ids: selectedIds,
        expires_at: expiresAt ? new Date(expiresAt).toISOString() : null,
        login_policy: loginPolicy,
      });
      onClose();
    } catch (e) {
      toast('danger', e instanceof ApiError ? e.detail : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      open
      title={title}
      onClose={onClose}
      dirty={isDirty(draft)}
      footer={
        <>
          <ModalCancelButton className="btn" />
          <button className="btn primary" style={{ marginLeft: 8 }} disabled={busy || !canSelect || selectedIds.length === 0} onClick={submit}>
            {t('common.confirm')}{selectedIds.length ? ` (${selectedIds.length})` : ''}
          </button>
        </>
      }
    >
      {loading ? <div className="admission-picker-empty" role="status">{t('instanceBinding.loadingAvailable')}{subject}…</div>
        : error ? <div className="admission-picker-empty" role="alert"><strong>{t('instanceBinding.couldNotLoad')}{subject}</strong><p>{error}</p><button className="btn" onClick={onReload}>{t('clusterWizard.common.retry')}</button></div>
        : candidates.length === 0 ? <div className="admission-picker-empty">
          <span className="admission-picker-empty__icon" aria-hidden="true">＋</span>
          <h3>{directoryCount === 0 ? t('instanceBinding.createToGetStarted', { subject }) : t('instanceBinding.allAreAlreadyAdded', { subject })}</h3>
          <p>{directoryCount === 0 ? t('instanceBinding.createAnEntryThenUseReturn', { subject }) : t('instanceBinding.closeThisDialogToEditExisting', { subject })}</p>
          {manageLink && <button className="btn primary" onClick={openDirectory}>{t('instanceBinding.open', { page: manageLink.page })} →</button>}
        </div> : <>
        <div className="admission-picker-toolbar"><div><strong>{t('instanceBinding.select', { subject })}</strong><p>{t('instanceBinding.missingAnEntryCreateItIn', { subject })}</p></div>{manageLink && <button className="btn" onClick={openDirectory}>{t('instanceBinding.open', { page: manageLink.page })} →</button>}</div>
        <input className="input w-full mb-2" aria-label={t('instanceBinding.search', { subject })} placeholder={t('instanceBinding.searchByNameOrId', { subject })} value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="admission-picker-list">
        {filtered.map((c) => (
          <label key={c.id}>
            <input type="checkbox" checked={sel.has(c.id)} onChange={() => toggle(c.id)} />
            <span className="min-w-0"><span className="block break-words">{c.label}</span>{c.sub && <span className="block text-xs text-muted mono break-all">{c.sub}</span>}</span>
          </label>
        ))}
        {filtered.length === 0 && (
          <div className="admission-picker-empty"><p>{t('instanceBinding.noMatch', { q, subject })}</p><button className="btn sm" onClick={() => setQ('')}>{t('instanceBinding.clearSearch')}</button></div>
        )}
      </div>
      <p className="text-xs text-muted mt-2">{t('instanceBinding.selectedYourSelectionAndLoginSettings', { length: selectedIds.length })}</p>
      </>}
      {showExpiresAt && canSelect ? (
        <>
          <label className="block mt-3">
            <span className="text-sm font-medium inline-flex items-center gap-1">
              {t('instanceDetail.accessPanel.instance.loginPolicy')}
              <HintTooltip
                text={t('instanceDetail.accessPanel.instance.loginPolicyHint')}
              />
            </span>
            <select
              className="select mt-1 w-full"
              value={loginPolicy}
              onChange={(e) => setLoginPolicy(e.target.value === 'deny' ? 'deny' : 'allow')}
            >
              <option value="allow">
                {t('instanceDetail.accessPanel.instance.loginAllow')}
              </option>
              <option value="deny">
                {t('instanceDetail.accessPanel.instance.loginDeny')}
              </option>
            </select>
          </label>
          <label className="block mt-3">
            <span className="text-sm font-medium">
              {t('instanceDetail.accessPanel.instance.expiresAt')}
            </span>
            <DateTimePicker
              className="mt-1 w-full"
              aria-label={t('instanceDetail.accessPanel.instance.expiresAt')}
              value={expiresAt}
              onChange={setExpiresAt}
            />
            <div className="text-[11px] text-muted mt-1">
              {t('instanceDetail.accessPanel.instance.expiresHint')}
            </div>
          </label>
        </>
      ) : null}
    </Modal>
  );
}
