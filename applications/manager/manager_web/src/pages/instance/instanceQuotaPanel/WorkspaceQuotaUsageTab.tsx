import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Empty } from '../../../components/Empty';
import { HintTooltip } from '../../../components/HintTooltip';
import { ListSearchInput } from '../../../components/ListSearchInput';
import { Pagination } from '../../../components/Pagination';
import { TableColumnFilter } from '../../../components/TableColumnFilter';
import { useAsync } from '../../../hooks/useAsync';
import { useListSearch } from '../../../hooks/useListSearch';
import {
  InstanceAgentResourceApi,
  isNoOrgGroupId,
  OrgApi,
  UserApi,
  WorkspaceQuotaApi,
} from '../../../services/api';
import type {
  WorkspaceQuotaUsage,
  WorkspaceQuotaUsageListResult,
  WorkspaceQuotaUsageStatus,
  WorkspaceQuotaUsageSummary,
} from '../../../types';
import { formatTime } from '../../../utils/format';

const STATUS_PILL: Record<WorkspaceQuotaUsageStatus, string> = {
  ok: 'ok',
  warn: 'warn',
  block: 'danger',
};

function statusLabel(
  t: ReturnType<typeof useTranslation>['t'],
  status: WorkspaceQuotaUsageStatus,
): string {
  if (status === 'warn') return t('instanceDetail.workspaceQuota.usage.statusWarn');
  if (status === 'block') return t('instanceDetail.workspaceQuota.usage.statusBlock');
  return t('instanceDetail.workspaceQuota.usage.statusOk');
}

function formatBytes(value: number | undefined | null): string {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value < 0) return '—';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size >= 10 || unit === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[unit]}`;
}

function usagePercent(used: number, limit: number): number | null {
  if (limit < 0) return null;
  if (limit === 0) return used > 0 ? 100 : 0;
  return Math.min(999, Math.round((used / limit) * 1000) / 10);
}

type SubjectNameMaps = {
  users: Record<string, string>;
  groups: Record<string, string>;
  bots: Record<string, string>;
};

const EMPTY_SUBJECT_NAMES: SubjectNameMaps = { users: {}, groups: {}, bots: {} };
const USAGE_LIST_PAGE_SIZE = 100;
const SUMMARY_TOP = 5;

function NameIdCell({ name, id }: { name: string; id: string }) {
  return (
    <td className="align-top max-w-[12rem]">
      <div className="text-text-strong font-medium truncate" title={name || undefined}>
        {name || '—'}
      </div>
      <div className="text-[11px] text-muted mono truncate" title={id || undefined}>
        {id || '—'}
      </div>
    </td>
  );
}

async function lookupEach(
  ids: string[],
  load: (id: string) => Promise<string>,
): Promise<Record<string, string>> {
  const names: Record<string, string> = {};
  await Promise.all(
    ids.map(async (id) => {
      try {
        const name = (await load(id)).trim();
        if (name) names[id] = name;
      } catch {
        /* Missing identities still show the ID. */
      }
    }),
  );
  return names;
}

async function loadAgentResourceNames(instanceId: string): Promise<Record<string, string>> {
  const names: Record<string, string> = {};
  let page = 1;
  const pageSize = 200;
  for (;;) {
    const data = await InstanceAgentResourceApi.listInstanceAgentResources(instanceId, {
      page,
      page_size: pageSize,
    });
    const items = data.items ?? [];
    for (const item of items) {
      const name = (item.resource_name || '').trim();
      if (item.resource_id && name) names[item.resource_id] = name;
    }
    if (items.length < pageSize || page * pageSize >= (data.total ?? 0)) break;
    page += 1;
  }
  return names;
}

async function resolveUsageSubjectNames(
  instanceId: string,
  rows: Array<Pick<WorkspaceQuotaUsage, 'user_id' | 'group_id' | 'bot_id'>>,
): Promise<SubjectNameMaps> {
  const userIds = [...new Set(rows.map((row) => row.user_id).filter(Boolean))];
  const groupIds = [
    ...new Set(rows.map((row) => row.group_id).filter((id) => id && !isNoOrgGroupId(id))),
  ];
  const [users, groups, bots] = await Promise.all([
    lookupEach(userIds, async (id) => {
      const user = await UserApi.get(id);
      return user.display_name || user.username || '';
    }),
    lookupEach(groupIds, async (id) => {
      const org = await OrgApi.get(id);
      return org.display_name || '';
    }),
    loadAgentResourceNames(instanceId).catch(() => ({})),
  ]);
  return { users, groups, bots };
}

async function listAllUsage(
  instanceId: string,
  status?: WorkspaceQuotaUsageStatus,
): Promise<{ items: WorkspaceQuotaUsage[]; summary: WorkspaceQuotaUsageSummary }> {
  const items: WorkspaceQuotaUsage[] = [];
  let page = 1;
  let summary: WorkspaceQuotaUsageSummary | undefined;
  for (;;) {
    const data = await WorkspaceQuotaApi.listUsage(instanceId, {
      page,
      page_size: USAGE_LIST_PAGE_SIZE,
      status,
    });
    if (page === 1) summary = data.summary;
    const batch = data.items ?? [];
    items.push(...batch);
    if (batch.length < USAGE_LIST_PAGE_SIZE || items.length >= (data.total ?? 0)) break;
    page += 1;
  }
  return {
    items,
    summary: summary ?? {
      subject_count: items.length,
      total_used_bytes: 0,
      ok_count: 0,
      warn_count: 0,
      block_count: 0,
      top_items: [],
    },
  };
}

function usageMatchesSearch(
  row: WorkspaceQuotaUsage,
  query: string,
  names: SubjectNameMaps,
  noOrgLabel: string,
): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  const orgName = isNoOrgGroupId(row.group_id) ? noOrgLabel : names.groups[row.group_id] || '';
  const fields = [
    names.users[row.user_id] || '',
    row.user_id,
    orgName,
    row.group_id,
    names.bots[row.bot_id] || '',
    row.bot_id,
  ];
  return fields.some((field) => field.toLowerCase().includes(needle));
}

function buildUsageSummary(rows: WorkspaceQuotaUsage[]): WorkspaceQuotaUsageSummary {
  let okCount = 0;
  let warnCount = 0;
  let blockCount = 0;
  let totalUsed = 0;
  for (const row of rows) {
    totalUsed += row.used_bytes;
    if (row.status === 'warn') warnCount += 1;
    else if (row.status === 'block') blockCount += 1;
    else okCount += 1;
  }
  const topItems = [...rows]
    .sort((a, b) => b.used_bytes - a.used_bytes)
    .slice(0, SUMMARY_TOP)
    .map((row) => ({
      user_id: row.user_id,
      group_id: row.group_id,
      bot_id: row.bot_id,
      used_bytes: row.used_bytes,
      limit_bytes: row.limit_bytes,
      status: row.status,
    }));
  return {
    subject_count: rows.length,
    total_used_bytes: totalUsed,
    ok_count: okCount,
    warn_count: warnCount,
    block_count: blockCount,
    top_items: topItems,
  };
}

function StatusDonut({
  ok,
  warn,
  block,
  emptyLabel,
  totalLabel,
  okLabel,
  warnLabel,
  blockLabel,
}: {
  ok: number;
  warn: number;
  block: number;
  emptyLabel: string;
  totalLabel: string;
  okLabel: string;
  warnLabel: string;
  blockLabel: string;
}) {
  const total = ok + warn + block;
  if (total <= 0) {
    return (
      <div className="flex h-40 items-center justify-center text-sm text-muted">{emptyLabel}</div>
    );
  }
  const r = 54;
  const c = 2 * Math.PI * r;
  const segs = [
    { value: ok, color: 'var(--ok)' },
    { value: warn, color: 'var(--warn)' },
    { value: block, color: 'var(--danger)' },
  ];
  let offset = 0;
  return (
    <div className="flex h-40 items-center justify-center gap-6">
      <svg width="140" height="140" viewBox="0 0 140 140" aria-hidden="true">
        <g transform="translate(70,70) rotate(-90)">
          {segs.map((seg) => {
            if (seg.value <= 0) return null;
            const len = (seg.value / total) * c;
            const node = (
              <circle
                key={seg.color}
                r={r}
                fill="none"
                stroke={seg.color}
                strokeWidth="18"
                strokeDasharray={`${len} ${c - len}`}
                strokeDashoffset={-offset}
              />
            );
            offset += len;
            return node;
          })}
        </g>
        <text
          x="70"
          y="66"
          textAnchor="middle"
          className="fill-current text-text-strong"
          style={{ fontSize: 22, fontWeight: 600 }}
        >
          {total}
        </text>
        <text
          x="70"
          y="86"
          textAnchor="middle"
          className="fill-current text-muted"
          style={{ fontSize: 11 }}
        >
          {totalLabel}
        </text>
      </svg>
      <div className="flex flex-col gap-2 text-xs">
        <LegendDot color="var(--ok)" label={`${okLabel} ${ok}`} />
        <LegendDot color="var(--warn)" label={`${warnLabel} ${warn}`} />
        <LegendDot color="var(--danger)" label={`${blockLabel} ${block}`} />
      </div>
    </div>
  );
}

function LegendDot({ color, label }: { color: string; label: string }) {
  return (
    <div className="flex items-center gap-2">
      <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: color }} />
      <span className="tabular-nums text-muted">{label}</span>
    </div>
  );
}

function TopUsageBars({
  items,
  emptyLabel,
  noOrgLabel,
}: {
  items: Array<Pick<WorkspaceQuotaUsage, 'user_id' | 'group_id' | 'bot_id' | 'used_bytes' | 'status'>>;
  emptyLabel: string;
  noOrgLabel: string;
}) {
  if (items.length === 0) {
    return (
      <div className="flex h-40 items-center justify-center text-sm text-muted">{emptyLabel}</div>
    );
  }
  const max = Math.max(...items.map((it) => it.used_bytes), 1);
  return (
    <div className="flex flex-col gap-2 py-1">
      {items.map((it) => {
        const pct =
          it.used_bytes <= 0 ? 0 : Math.max(2, Math.round((it.used_bytes / max) * 100));
        const barClass =
          it.status === 'block' ? 'bg-[var(--danger)]' : it.status === 'warn' ? 'bg-[var(--warn)]' : 'bg-[var(--accent)]';
        const groupLabel = isNoOrgGroupId(it.group_id) ? noOrgLabel : it.group_id;
        const subjectLabel = `${it.user_id} | ${groupLabel} | ${it.bot_id}`;
        return (
          <div key={`${it.user_id}|${it.group_id}|${it.bot_id}`} className="min-w-0">
            <div className="mb-0.5 flex items-center justify-between gap-2 text-[11px]">
              <span className="min-w-0 truncate mono text-muted" title={subjectLabel}>
                {subjectLabel}
              </span>
              <span className="shrink-0 tabular-nums text-text-strong">{formatBytes(it.used_bytes)}</span>
            </div>
            <div className="h-2 overflow-hidden rounded" style={{ background: 'var(--border)' }}>
              <div className={`h-full rounded ${barClass}`} style={{ width: `${pct}%` }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function WorkspaceQuotaUsageTab({ instanceId, refreshKey = 0 }: { instanceId: string; refreshKey?: number }) {
  const { t } = useTranslation();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(5);
  const [statusFilter, setStatusFilter] = useState('');
  const { searchInput, setSearchInput, searchQuery } = useListSearch();
  const noOrgLabel = t('approvals.noOrg');
  const statusValue = (statusFilter || undefined) as WorkspaceQuotaUsageStatus | undefined;

  useEffect(() => {
    setPage(1);
  }, [instanceId, searchQuery, statusFilter]);

  const { data, loading, error, reload } = useAsync(
    async (): Promise<WorkspaceQuotaUsageListResult> => {
      if (!searchQuery) {
        return WorkspaceQuotaApi.listUsage(instanceId, {
          page,
          page_size: pageSize,
          status: statusValue,
        });
      }
      const all = await listAllUsage(instanceId, statusValue);
      const names = await resolveUsageSubjectNames(instanceId, all.items);
      const filtered = all.items.filter((row) =>
        usageMatchesSearch(row, searchQuery, names, noOrgLabel),
      );
      const start = (page - 1) * pageSize;
      return {
        items: filtered.slice(start, start + pageSize),
        total: filtered.length,
        page,
        page_size: pageSize,
        summary: buildUsageSummary(filtered),
      };
    },
    [instanceId, page, pageSize, statusFilter, searchQuery, refreshKey, noOrgLabel],
  );

  const rows = data?.items ?? [];
  const summary = data?.summary;
  const subjectKey = rows
    .map((row) => `${row.user_id}\0${row.group_id}\0${row.bot_id}`)
    .join('\n');
  const { data: subjectNames } = useAsync(
    () => (rows.length === 0 ? Promise.resolve(EMPTY_SUBJECT_NAMES) : resolveUsageSubjectNames(instanceId, rows)),
    [instanceId, subjectKey],
    { keepPreviousData: true },
  );
  const names = subjectNames ?? EMPTY_SUBJECT_NAMES;

  useEffect(() => {
    if (!data || loading) return;
    const totalPages = Math.max(1, Math.ceil((data.total ?? 0) / pageSize));
    if (page > totalPages) setPage(totalPages);
  }, [data, loading, page, pageSize]);

  const statusOptions = useMemo(
    () => [
      { value: '', label: t('common.all') },
      { value: 'ok', label: t('instanceDetail.workspaceQuota.usage.statusOk') },
      { value: 'warn', label: t('instanceDetail.workspaceQuota.usage.statusWarn') },
      { value: 'block', label: t('instanceDetail.workspaceQuota.usage.statusBlock') },
    ],
    [t],
  );

  return (
    <div className="quota-section__content">
      <div className="page-header quota-section__header">
        <div className="quota-section__heading">
          <h5 className="quota-section__title">{t('instanceDetail.workspaceQuota.usage.title')}</h5>
          <p className="quota-section__description">{t('instanceDetail.workspaceQuota.usage.subtitle')}</p>
        </div>
        <div className="quota-section__search-actions">
          <ListSearchInput
            value={searchInput}
            onChange={setSearchInput}
            placeholder={t('instanceDetail.workspaceQuota.usage.searchPlaceholder')}
          />
          <button type="button" className="btn sm" onClick={() => void reload()}>
            {t('common.refresh')}
          </button>
        </div>
      </div>

      <div className="quota-section__spaced grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          label={t('instanceDetail.workspaceQuota.usage.subjectCount')}
          hint={t('instanceDetail.workspaceQuota.usage.subjectCountHint')}
          value={summary ? String(summary.subject_count) : '—'}
        />
        <StatCard
          label={t('instanceDetail.workspaceQuota.usage.totalUsed')}
          value={summary ? formatBytes(summary.total_used_bytes) : '—'}
        />
        <StatCard
          label={t('instanceDetail.workspaceQuota.usage.warnCount')}
          value={summary ? String(summary.warn_count) : '—'}
          tone="warn"
        />
        <StatCard
          label={t('instanceDetail.workspaceQuota.usage.blockCount')}
          value={summary ? String(summary.block_count) : '—'}
          tone="danger"
        />
      </div>

      <div className="quota-section__spaced grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="card">
          <div className="mb-2 text-sm font-medium text-text-strong">
            {t('instanceDetail.workspaceQuota.usage.statusChart')}
          </div>
          <StatusDonut
            ok={summary?.ok_count ?? 0}
            warn={summary?.warn_count ?? 0}
            block={summary?.block_count ?? 0}
            emptyLabel={t('common.empty')}
            totalLabel={t('instanceDetail.workspaceQuota.usage.subjectCount')}
            okLabel={t('instanceDetail.workspaceQuota.usage.statusOk')}
            warnLabel={t('instanceDetail.workspaceQuota.usage.statusWarn')}
            blockLabel={t('instanceDetail.workspaceQuota.usage.statusBlock')}
          />
        </div>
        <div className="card">
          <div className="mb-2 text-sm font-medium text-text-strong">
            {t('instanceDetail.workspaceQuota.usage.topChart')}
          </div>
          <TopUsageBars
            items={summary?.top_items ?? []}
            emptyLabel={t('common.empty')}
            noOrgLabel={t('approvals.noOrg')}
          />
        </div>
      </div>

      <div className="quota-section__table">
        {loading ? (
          <div className="p-4 text-sm text-muted">{t('common.loading')}</div>
        ) : error ? (
          <div className="p-4 text-sm text-danger">{t('errors.loadFailed', { detail: error })}</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="table w-max min-w-full">
              <thead>
                <tr>
                  <th>{t('instanceDetail.workspaceQuota.usage.userId')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.groupId')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.botId')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.used')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.limit')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.percent')}</th>
                  <th>
                    <TableColumnFilter
                      label={t('instanceDetail.workspaceQuota.usage.status')}
                      value={statusFilter}
                      options={statusOptions}
                      onChange={(value) => {
                        setStatusFilter(value);
                        setPage(1);
                      }}
                    />
                  </th>
                  <th>{t('instanceDetail.workspaceQuota.usage.policyId')}</th>
                  <th>{t('instanceDetail.workspaceQuota.usage.reportedAt')}</th>
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 ? (
                  <tr>
                    <td colSpan={9}>
                      <Empty text={t('instanceDetail.workspaceQuota.usage.empty')} />
                    </td>
                  </tr>
                ) : (
                  rows.map((row) => {
                    const pct = usagePercent(row.used_bytes, row.limit_bytes);
                    return (
                      <tr key={`${row.user_id}|${row.group_id}|${row.bot_id}`}>
                        <NameIdCell name={names.users[row.user_id] || ''} id={row.user_id} />
                        <NameIdCell
                          name={
                            isNoOrgGroupId(row.group_id)
                              ? noOrgLabel
                              : names.groups[row.group_id] || ''
                          }
                          id={row.group_id}
                        />
                        <NameIdCell name={names.bots[row.bot_id] || ''} id={row.bot_id} />
                        <td className="whitespace-nowrap tabular-nums">{formatBytes(row.used_bytes)}</td>
                        <td className="whitespace-nowrap tabular-nums">
                          {row.limit_bytes < 0
                            ? t('instanceDetail.workspaceQuota.unlimited')
                            : formatBytes(row.limit_bytes)}
                        </td>
                        <td className="whitespace-nowrap tabular-nums">
                          {pct == null ? '—' : `${pct}%`}
                        </td>
                        <td className="whitespace-nowrap">
                          <span className={`pill sm ${STATUS_PILL[row.status] ?? 'muted'}`}>
                            {statusLabel(t, row.status)}
                          </span>
                        </td>
                        <td className="mono text-[11px] text-muted max-w-[10rem] truncate" title={row.source_policy_id}>
                          {row.source_policy_id || '—'}
                        </td>
                        <td className="mono text-[11px] text-muted whitespace-nowrap">
                          {formatTime(row.reported_at)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {data && (data.total ?? rows.length) > 0 && (
        <div className="quota-section__footer">
          <Pagination
            page={page}
            pageSize={pageSize}
            total={data.total ?? rows.length}
            loading={loading}
            error={error}
            onChange={(nextPage, nextPageSize) => {
              setPage(nextPage);
              setPageSize(nextPageSize);
            }}
          />
        </div>
      )}
    </div>
  );
}

function StatCard({
  label,
  value,
  tone,
  hint,
}: {
  label: string;
  value: string;
  tone?: 'warn' | 'danger';
  hint?: string;
}) {
  const valueClass =
    tone === 'danger' ? 'text-[var(--danger)]' : tone === 'warn' ? 'text-[var(--warn)]' : 'text-text-strong';
  return (
    <div className="card !py-3">
      <div className="flex items-center gap-1 text-[11px] text-muted">
        <span>{label}</span>
        {hint ? <HintTooltip text={hint} /> : null}
      </div>
      <div className={`mt-1 text-xl font-semibold tabular-nums ${valueClass}`}>{value}</div>
    </div>
  );
}
