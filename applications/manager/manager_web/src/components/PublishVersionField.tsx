import { useTranslation } from 'react-i18next';
import {
  checkPublishVersion,
  nextConfigVersion,
  publishVersionError,
} from '../utils/configVersion';

type Props = {
  value: string;
  onChange: (value: string) => void;
  versions: Array<{ version: string } | string>;
  disabled?: boolean;
};

/** 发布弹窗中的版本号输入：默认最新修订号 +1，允许用户改成更大的合法版本。 */
export function PublishVersionField({ value, onChange, versions, disabled }: Props) {
  const { t } = useTranslation();
  const check = checkPublishVersion(value, versions);
  const error = publishVersionError(check);
  const suggested = nextConfigVersion(versions);

  return (
    <label className="block">
      <span className="text-sm font-medium">{t('clusterVersion.versionNumber')}</span>
      <input
        className="input mt-1 w-full"
        value={value}
        maxLength={32}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        onChange={(e) => onChange(e.target.value)}
        placeholder={suggested}
      />
      <p className={`text-[11px] mt-1 ${error ? 'text-danger' : 'text-muted'}`}>
        {error
          || t('configVersion.defaultsToTheLatestVersionWith', { suggested })}
      </p>
    </label>
  );
}
