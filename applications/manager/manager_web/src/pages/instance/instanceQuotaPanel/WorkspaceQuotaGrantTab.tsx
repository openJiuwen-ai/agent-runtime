import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../../auth/AuthContext';
import {
  hasPermission,
  InstanceAgentResourceApi,
  isNoOrgGroupId,
  OrgApi,
  UserApi,
  WorkspaceQuotaApi,
} from '../../../services/api';
import { useAsync } from '../../../hooks/useAsync';
import { useListSearch } from '../../../hooks/useListSearch';
import type { WorkspaceQuotaGrant } from '../../../types';
import { Empty } from '../../../components/Empty';
import { ConfirmDialog } from '../../../components/ConfirmDialog';
import { Pagination } from '../../../components/Pagination';
import { Switch } from '../../../components/Switch';
import {
  TableColumnSort,
  type ColumnSortValue,
} from '../../../components/TableColumnSort';
import { ListSearchInput } from '../../../components/ListSearchInput';
import { toast } from '../../../stores/uiStore';
import { formatTime } from '../../../utils/format';
import { quotaErrorMessage } from '../../../utils/quotaError';

type GrantSortField =
  | 'user_id'
  | 'group_id'
  | 'bot_id'
  | 'limit_bytes'
  | 'soft_percent'
  | 'hard_percent'
  | 'source_order_num'
  | 'updated_at';

const DEFAULT_SORT_FIELD: GrantSortField = 'updated_at';
const GIB = 1024 ** 3;

function formatQuota(bytes: number, unlimitedLabel: string): string {
  if (bytes === -1) return unlimitedLabel;
  if (bytes === 0) return '0 B';
  const gib = bytes / GIB;
  if (gib >= 1 && Math.abs(gib - Math.round(gib)) < 1e-6) return `${Math.round(gib)} GiB`;
  if (gib >= 0.01) return `${gib.toFixed(2)} GiB`;
  return `${bytes} B`;
}

type SubjectNameMaps = {
  users: Record<string, string>;
  groups: Record<string, string>;
  bots: Record<string, string>;
};

const EMPTY_SUBJECT_NAMES: SubjectNameMaps = { users: {}, groups: {}, bots: {} };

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

async function resolveGrantSubjectNames(
  instanceId: string,
  rows: WorkspaceQuotaGrant[],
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

async function listAllGrants(
  instanceId: string,
  sortBy: GrantSortField,
  sortOrder: 'asc' | 'desc',
): Promise<WorkspaceQuotaGrant[]> {
  const items: WorkspaceQuotaGrant[] = [];
  let page = 1;
  const pageSize = 200;
  for (;;) {
    const data = await WorkspaceQuotaApi.listGrants(instanceId, {
      page,
      page_size: pageSize,
      sort_by: sortBy,
      sort_order: sortOrder,
    });
    const batch = data.items ?? [];
    items.push(...batch);
    if (batch.length < pageSize || items.length >= (data.total ?? 0)) break;
    page += 1;
  }
  return items;
}

function grantMatchesSearch(
  row: WorkspaceQuotaGrant,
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
    row.source_order_num,
  ];
  return fields.some((field) => field.toLowerCase().includes(needle));
}

export function WorkspaceQuotaGrantTab({
  instanceId,
  onChange,
}: {
  instanceId: string;
  onChange?: () => void;
}) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const canWrite = hasPermission(user, 'quota:write');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [sortBy, setSortBy] = useState<GrantSortField>(DEFAULT_SORT_FIELD);
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');
  const { searchInput, setSearchInput, searchQuery } = useListSearch();
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<WorkspaceQuotaGrant | null>(null);
  const [disableTarget, setDisableTarget] = useState<WorkspaceQuotaGrant | null>(null);

  const sortOptions = useMemo(
    () => [
      { value: 'asc' as const, label: t('common.sortAsc') },
      { value: 'desc' as const, label: t('common.sortDesc') },
      { value: '' as const, label: t('common.sortDefault') },
    ],
    [t],
  );

  const handleSortChange = (field: GrantSortField, value: ColumnSortValue) => {
    if (value === '') {
      setSortBy(DEFAULT_SORT_FIELD);
      setSortOrder('desc');
    } else {
      setSortBy(field);
      setSortOrder(value);
    }
    setPage(1);
  };

  useEffect(() => {
    setPage(1);
  }, [instanceId, searchQuery]);

  const noOrgLabel = t('approvals.noOrg');
  const { data, loading, error, reload } = useAsync(
    async () => {
      if (!searchQuery) {
        return WorkspaceQuotaApi.listGrants(instanceId, {
          page,
          page_size: pageSize,
          sort_by: sortBy,
          sort_order: sortOrder,
        });
      }
      const allRows = await listAllGrants(instanceId, sortBy, sortOrder);
      const names = await resolveGrantSubjectNames(instanceId, allRows);
      const filtered = allRows.filter((row) =>
        grantMatchesSearch(row, searchQuery, names, noOrgLabel),
      );
      const start = (page - 1) * pageSize;
      return {
        items: filtered.slice(start, start + pageSize),
        total: filtered.length,
        page,
        page_size: pageSize,
      };
    },
    [instanceId, page, pageSize, searchQuery, sortBy, sortOrder, noOrgLabel],
  );

  const rows = data?.items ?? [];
  const subjectKey = rows
    .map((row) => `${row.user_id}\0${row.group_id}\0${row.bot_id}`)
    .join('\n');
  const { data: subjectNames } = useAsync(
    () => (rows.length === 0 ? Promise.resolve(EMPTY_SUBJECT_NAMES) : resolveGrantSubjectNames(instanceId, rows)),
    [instanceId, subjectKey],
    { keepPreviousData: true },
  );
  const names = subjectNames ?? EMPTY_SUBJECT_NAMES;

  useEffect(() => {
    if (!data || loading) return;
    const totalPages = Math.max(1, Math.ceil((data.total ?? 0) / pageSize));
    if (page > totalPages) setPage(totalPages);
  }, [data, loading, page, pageSize]);

  const patchEnabled = async (row: WorkspaceQuotaGrant, enabled: boolean) => {
    if (!canWrite || togglingId) return;
    setTogglingId(row.grant_id);
    try {
      await WorkspaceQuotaApi.updateGrant(instanceId, row.grant_id, { enabled });
      toast('success', t('success.saved'));
      await reload();
      onChange?.();
    } catch (e) {
      toast('danger', quotaErrorMessage(e, t, 'save'));
    } finally {
      setTogglingId(null);
    }
  };

  const remove = async (row: WorkspaceQuotaGrant) => {
    if (!canWrite) return;
    try {
      await WorkspaceQuotaApi.removeGrant(instanceId, row.grant_id);
      toast('success', t('success.deleted'));
      setDeleting(null);
      await reload();
      onChange?.();
    } catch (e) {
      toast('danger', quotaErrorMessage(e, t, 'delete'));
    }
  };

  return (
    <>
      <div className="quota-section__content">
        <div className="page-header quota-section__header">
          <div className="quota-section__heading">
            <h5 className="quota-section__title">{t('instanceDetail.workspaceQuota.tabs.grant')}</h5>
            <p className="quota-section__description">{t('instanceDetail.workspaceQuota.grant.subtitle')}</p>
          </div>
          <div className="quota-section__search-actions">
            <ListSearchInput
              value={searchInput}
              onChange={setSearchInput}
              placeholder={t('instanceDetail.workspaceQuota.grant.searchPlaceholder')}
            />
            <button className="btn sm" onClick={() => void reload()}>
              {t('common.refresh')}
            </button>
          </div>
        </div>
        <div className="quota-section__hint">
          <div className="cost-hint" role="note">
            <svg
              className="cost-hint__icon"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              strokeWidth={2}
              aria-hidden="true"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M12 9v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z"
              />
            </svg>
            <span>{t('instanceDetail.workspaceQuota.grant.versionHint')}</span>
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
                    {(
                      [
                        ['user_id', t('instanceDetail.workspaceQuota.grant.userId')],
                        ['group_id', t('instanceDetail.workspaceQuota.grant.groupId')],
                        ['bot_id', t('instanceDetail.workspaceQuota.grant.botId')],
                        ['limit_bytes', t('instanceDetail.workspaceQuota.limit')],
                        ['source_order_num', t('instanceDetail.workspaceQuota.grant.orderNum')],
                      ] as Array<[GrantSortField, string]>
                    ).map(([field, label]) => (
                      <th key={field}>
                        <TableColumnSort
                          label={label}
                          value={sortBy === field ? sortOrder : ''}
                          options={sortOptions}
                          onChange={(value) => handleSortChange(field, value)}
                        />
                      </th>
                    ))}
                    <th>{t('common.enabled')}</th>
                    <th>
                      <TableColumnSort
                        label={t('instanceDetail.workspaceQuota.updatedAt')}
                        value={sortBy === 'updated_at' ? sortOrder : ''}
                        options={sortOptions}
                        onChange={(value) => handleSortChange('updated_at', value)}
                      />
                    </th>
                    <th className="whitespace-nowrap min-w-[9.5rem]">{t('common.actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 ? (
                    <tr>
                      <td colSpan={8}>
                        <Empty text={t('instanceDetail.workspaceQuota.grant.empty')} />
                      </td>
                    </tr>
                  ) : (
                    rows.map((row) => (
                      <tr key={row.grant_id}>
                        <NameIdCell name={names.users[row.user_id] || ''} id={row.user_id} />
                        <NameIdCell
                          name={
                            isNoOrgGroupId(row.group_id)
                              ? t('approvals.noOrg')
                              : names.groups[row.group_id] || ''
                          }
                          id={row.group_id}
                        />
                        <NameIdCell name={names.bots[row.bot_id] || ''} id={row.bot_id} />
                        <td className="whitespace-nowrap tabular-nums">
                          {formatQuota(row.limit_bytes, t('instanceDetail.workspaceQuota.unlimited'))}
                        </td>
                        <td className="whitespace-nowrap">{row.source_order_num}</td>
                        <td>
                          <Switch
                            checked={row.enabled}
                            disabled={!canWrite || togglingId === row.grant_id}
                            aria-label={row.enabled ? t('common.enabled') : t('common.disabled')}
                            onChange={(enabled) => {
                              if (!enabled) {
                                setDisableTarget(row);
                                return;
                              }
                              void patchEnabled(row, true);
                            }}
                          />
                        </td>
                        <td className="whitespace-nowrap">{formatTime(row.updated_at)}</td>
                        <td>
                          {canWrite ? (
                            <button className="btn danger sm" onClick={() => setDeleting(row)}>
                              {t('common.delete')}
                            </button>
                          ) : (
                            '—'
                          )}
                        </td>
                      </tr>
                    ))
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
      <ConfirmDialog
        open={disableTarget != null}
        title={t('instanceDetail.workspaceQuota.grant.disableTitle')}
        message={t('instanceDetail.workspaceQuota.grant.disableMessage')}
        danger
        onClose={() => setDisableTarget(null)}
        onConfirm={() => {
          if (disableTarget) void patchEnabled(disableTarget, false);
          setDisableTarget(null);
        }}
      />
      <ConfirmDialog
        open={deleting != null}
        title={t('instanceDetail.workspaceQuota.grant.deleteTitle')}
        message={t('instanceDetail.workspaceQuota.grant.deleteMessage')}
        danger
        onClose={() => setDeleting(null)}
        onConfirm={() => {
          if (deleting) void remove(deleting);
        }}
      />
    </>
  );
}
