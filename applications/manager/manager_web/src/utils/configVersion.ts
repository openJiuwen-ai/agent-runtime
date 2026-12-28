import i18n from '../i18n';

/**
 * 配置版本号：主版本.次版本.修订版本（如 1.0.0）。
 * 与产品展示版本 `VITE_PRODUCT_VERSION` 无关；配置版本不带 `v` 前缀。
 */

export const INITIAL_CONFIG_VERSION = '1.0.0';

const SEMVER_RE = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const LEGACY_VN_RE = /^v(\d+)$/i;

export type SemVer = {
  major: number;
  minor: number;
  patch: number;
};

export function parseConfigVersion(raw: string | null | undefined): SemVer | null {
  if (!raw) return null;
  const value = raw.trim();
  const semver = SEMVER_RE.exec(value);
  if (semver) {
    return {
      major: Number(semver[1]),
      minor: Number(semver[2]),
      patch: Number(semver[3]),
    };
  }
  const legacy = LEGACY_VN_RE.exec(value);
  if (legacy) {
    const n = Number(legacy[1]);
    if (n >= 1) {
      // 旧 Mock：v1 → 1.0.0，v2 → 1.0.1
      return { major: 1, minor: 0, patch: n - 1 };
    }
  }
  return null;
}

export function formatConfigVersion(parts: SemVer): string {
  return `${parts.major}.${parts.minor}.${parts.patch}`;
}

/** 将旧 `vN` 或已是 semver 的值规范为 `x.y.z`；无法识别则原样返回。 */
export function normalizeConfigVersion(raw: string | null | undefined): string | null {
  if (raw == null || raw === '') return raw ?? null;
  const parsed = parseConfigVersion(raw);
  return parsed ? formatConfigVersion(parsed) : raw;
}

export function compareConfigVersion(a: string, b: string): number {
  const pa = parseConfigVersion(a);
  const pb = parseConfigVersion(b);
  if (!pa && !pb) return a.localeCompare(b);
  if (!pa) return -1;
  if (!pb) return 1;
  if (pa.major !== pb.major) return pa.major - pb.major;
  if (pa.minor !== pb.minor) return pa.minor - pb.minor;
  return pa.patch - pb.patch;
}

export function maxConfigVersion(versions: Array<{ version: string } | string>): string | null {
  let best: string | null = null;
  for (const item of versions) {
    const raw = typeof item === 'string' ? item : item.version;
    const normalized = normalizeConfigVersion(raw);
    if (!normalized || !parseConfigVersion(normalized)) continue;
    if (!best || compareConfigVersion(normalized, best) > 0) {
      best = normalized;
    }
  }
  return best;
}

/**
 * 下一发布号：尚无版本时为 `1.0.0`；否则在当前最高版本上把修订号 +1。
 * 本期发布不区分主/次/修订升级入口。
 */
export function nextConfigVersion(versions: Array<{ version: string } | string>): string {
  const current = maxConfigVersion(versions);
  if (!current) return INITIAL_CONFIG_VERSION;
  const parsed = parseConfigVersion(current);
  if (!parsed) return INITIAL_CONFIG_VERSION;
  return formatConfigVersion({ ...parsed, patch: parsed.patch + 1 });
}

export type PublishVersionIssue = 'empty' | 'format' | 'not_greater';

export type PublishVersionCheck =
  | { ok: true; version: string; latest: string | null }
  | { ok: false; issue: PublishVersionIssue; latest: string | null };

/** 发布版本号须为 MAJOR.MINOR.PATCH，且大于当前最新版本号。 */
export function checkPublishVersion(
  raw: string,
  versions: Array<{ version: string } | string>,
): PublishVersionCheck {
  const latest = maxConfigVersion(versions);
  const value = raw.trim();
  if (!value) return { ok: false, issue: 'empty', latest };
  const parsed = parseConfigVersion(value);
  if (!parsed || !SEMVER_RE.test(value)) return { ok: false, issue: 'format', latest };
  const version = formatConfigVersion(parsed);
  if (latest && compareConfigVersion(version, latest) <= 0) {
    return { ok: false, issue: 'not_greater', latest };
  }
  return { ok: true, version, latest };
}

export function publishVersionError(check: PublishVersionCheck): string | null {
  if (check.ok) return null;
  if (check.issue === 'empty') return i18n.t('configVersion.enterVersion');
  if (check.issue === 'format') {
    return i18n.t('configVersion.mustBeSemver');
  }
  return i18n.t('configVersion.mustBeGreater', { latest: check.latest });
}
