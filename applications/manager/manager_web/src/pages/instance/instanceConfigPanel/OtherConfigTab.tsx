import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ApiError, ModelResponseLanguageDefaultApi, UserPreferenceDefaultApi } from '../../../services/api';
import type { ModelResponseLanguage, PreferredLanguage } from '../../../types/applicationConfig';
import { toast } from '../../../stores/uiStore';
import { formatTime } from '../../../utils/format';

interface Props {
  instanceId: string;
}

const OPTIONS: PreferredLanguage[] = ['zh', 'en'];
const MODEL_OPTIONS: ModelResponseLanguage[] = ['auto', 'zh', 'en'];

export function OtherConfigTab({ instanceId }: Props) {
  const { t } = useTranslation();
  const [language, setLanguage] = useState<PreferredLanguage>('zh');
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [hasRemoteConfig, setHasRemoteConfig] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<string | null | undefined>();
  const [saving, setSaving] = useState(false);
  const [modelLanguage, setModelLanguage] = useState<ModelResponseLanguage>('auto');
  const [modelHasRemote, setModelHasRemote] = useState(false);
  const [modelUpdatedAt, setModelUpdatedAt] = useState<string | null | undefined>();
  const [modelLoadError, setModelLoadError] = useState<string | null>(null);
  const [modelSaving, setModelSaving] = useState(false);

  const reload = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const data = await UserPreferenceDefaultApi.get(instanceId);
      setLanguage(data.preferred_language);
      setHasRemoteConfig(true);
      setUpdatedAt(data.updated_at);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setLanguage('zh');
        setHasRemoteConfig(false);
        setUpdatedAt(undefined);
      } else {
        setLoadError(e instanceof ApiError ? e.detail : (e as Error).message);
      }
    } finally {
      setLoading(false);
    }
    setModelLoadError(null);
    try {
      const model = await ModelResponseLanguageDefaultApi.get(instanceId);
      setModelLanguage(model.model_response_language);
      setModelHasRemote(true);
      setModelUpdatedAt(model.updated_at);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setModelLanguage('auto');
        setModelHasRemote(false);
        setModelUpdatedAt(undefined);
      } else {
        setModelLoadError(e instanceof ApiError ? e.detail : (e as Error).message);
      }
    }
  }, [instanceId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const save = async () => {
    setSaving(true);
    try {
      const data = await UserPreferenceDefaultApi.upsert(instanceId, {
        preferred_language: language,
      });
      setLanguage(data.preferred_language);
      setHasRemoteConfig(true);
      setUpdatedAt(data.updated_at);
      toast('success', t('success.saved'));
    } catch (e) {
      toast(
        'danger',
        t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }),
      );
    } finally {
      setSaving(false);
    }
  };

  const saveModel = async () => {
    setModelSaving(true);
    try {
      const data = await ModelResponseLanguageDefaultApi.upsert(instanceId, {
        model_response_language: modelLanguage,
      });
      setModelLanguage(data.model_response_language);
      setModelHasRemote(true);
      setModelUpdatedAt(data.updated_at);
      toast('success', t('success.saved'));
    } catch (e) {
      toast(
        'danger',
        t('errors.saveFailed', { detail: e instanceof ApiError ? e.detail : (e as Error).message }),
      );
    } finally {
      setModelSaving(false);
    }
  };

  if (loading) {
    return <div className="p-4 text-sm text-muted">{t('common.loading')}</div>;
  }

  if (loadError) {
    return (
      <div className="p-4 text-sm text-danger">
        {t('errors.loadFailed', { detail: loadError })}
        <button className="btn sm ml-2" onClick={() => void reload()}>
          {t('common.refresh')}
        </button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2 flex-wrap">
        {hasRemoteConfig && (
          <>
            <span className="pill sm ok">
              <span className="statusDot ok" />
              {t('instanceConfig.other.managed')}
            </span>
            {updatedAt && (
              <span className="text-[11px] text-muted mono">{formatTime(updatedAt)}</span>
            )}
          </>
        )}
        <button className="btn sm" onClick={() => void reload()}>
          {t('common.refresh')}
        </button>
        <button className="btn primary sm" onClick={() => void save()} disabled={saving}>
          {saving ? t('common.loading') : t('common.save')}
        </button>
      </div>

      <p className="text-[12px] text-muted leading-relaxed">{t('instanceConfig.other.intro')}</p>

      <div className="card">
        <label className="label">{t('instanceConfig.other.preferredLanguage')}</label>
        <p className="text-[11px] text-muted mb-1">
          {t('instanceConfig.other.preferredLanguageHint')}
        </p>
        <select
          className="input w-full max-w-xs"
          value={language}
          onChange={(e) => setLanguage(e.target.value as PreferredLanguage)}
        >
          {OPTIONS.map((opt) => (
            <option key={opt} value={opt}>
              {t(`instanceConfig.other.lang.${opt}`)}
            </option>
          ))}
        </select>
      </div>

      <div className="card">
        <label className="label">{t('instanceConfig.other.modelResponseLanguage')}</label>
        <p className="text-[11px] text-muted mb-1">
          {t('instanceConfig.other.modelResponseLanguageHint')}
        </p>
        {modelLoadError ? (
          <p className="text-sm text-danger">{modelLoadError}</p>
        ) : (
          <>
            {modelHasRemote && modelUpdatedAt && (
              <span className="text-[11px] text-muted mono">{formatTime(modelUpdatedAt)}</span>
            )}
            <select
              className="input w-full max-w-xs"
              value={modelLanguage}
              onChange={(e) => setModelLanguage(e.target.value as ModelResponseLanguage)}
            >
              {MODEL_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {t(`instanceConfig.other.modelLang.${opt}`)}
                </option>
              ))}
            </select>
            <button
              className="btn primary sm mt-2"
              onClick={() => void saveModel()}
              disabled={modelSaving}
            >
              {modelSaving ? t('common.loading') : t('common.save')}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
