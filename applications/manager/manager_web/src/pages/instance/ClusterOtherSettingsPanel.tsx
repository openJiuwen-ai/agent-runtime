import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../auth/AuthContext';
import { useRouter } from '../../router';
import { hasPermission, isPlatformAdmin, isWorkspaceQuotaEnabled } from '../../services/api';
import { clusterSettingSections, type ClusterSettingSection } from '../../utils/clusterNavigation';
import { LogMaskingTab } from './instanceConfigPanel/LogMaskingTab';
import { ContentMaskingTab } from './instanceConfigPanel/ContentMaskingTab';
import { LoggingTab } from './instanceConfigPanel/LoggingTab';
import { AuditLogTab } from './instanceConfigPanel/AuditLogTab';
import { OtherConfigTab } from './instanceConfigPanel/OtherConfigTab';
import { WorkspaceQuotaPanel } from './instanceQuotaPanel/WorkspaceQuotaPanel';
import { TeamQuotaPanel } from './instanceQuotaPanel/TeamQuotaPanel';
import { SwarmflowPanel } from './instanceQuotaPanel/SwarmflowPanel';
import './ClusterOtherSettingsPanel.css';

type Setting = { id: ClusterSettingSection; title: string; description: string; unavailable?: string; content?: ReactNode };
type SettingGroup = { id: string; title: string; description: string; items: Setting[] };

/** One mounted editor per section: navigating the directory never discards edits. */
export function ClusterOtherSettingsPanel({ instanceId }: { instanceId: string }) {
  const { i18n } = useTranslation();
  const { user } = useAuth();
  const { path, params, navigate } = useRouter();
  const tr = (cn: string, en: string) => i18n.language.startsWith('zh') ? cn : en;
  const admin = isPlatformAdmin(user);
  const quotaRead = hasPermission(user, 'quota:read');
  const workspaceEnabled = isWorkspaceQuotaEnabled(user);
  const requestedRaw = params.get('setting');
  // 旧书签 setting=advanced → 默认语言区段 other
  const requested = requestedRaw === 'advanced' ? 'other' : requestedRaw;
  const initial = clusterSettingSections.includes(requested as ClusterSettingSection) ? requested as ClusterSettingSection : 'log-masking';
  const [active, setActive] = useState<ClusterSettingSection>(initial);
  const compactDirectory = useRef<HTMLLabelElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const sections = useRef<Partial<Record<ClusterSettingSection, HTMLElement>>>({});
  const pendingAnchor = useRef<ClusterSettingSection | null>(requested ? initial : null);
  const emittedQuery = useRef<string | null | undefined>(undefined);
  const route = useRef({ path, params, navigate });
  route.current = { path, params, navigate };

  const directoryOffset = useCallback((container: HTMLElement) => {
    const height = compactDirectory.current?.getBoundingClientRect().height || 0;
    // Sticky positioning starts at the scroll container's padded content edge.
    return height ? height + (parseFloat(getComputedStyle(container).paddingTop) || 0) : 0;
  }, []);

  const writeAnchor = useCallback((id: ClusterSettingSection, replace: boolean) => {
    const current = route.current;
    // A queued scroll callback must not undo navigation to another cluster tab.
    if (!window.location.pathname.endsWith(current.path)) return;
    if (current.params.get('setting') === id) return;
    const query = new URLSearchParams(current.params);
    query.set('setting', id);
    emittedQuery.current = id;
    current.navigate(`${current.path}?${query}`, { replace });
  }, []);

  const alignAnchor = useCallback((id: ClusterSettingSection) => {
    const container = content.current?.closest<HTMLElement>('main.content');
    const section = sections.current[id];
    if (!container || !section) return;
    const top = section.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop;
    const offset = directoryOffset(container) + 16;
    container.scrollTo({ top: Math.max(0, top - offset), behavior: 'auto' });
  }, [directoryOffset]);

  const locate = (id: ClusterSettingSection) => {
    pendingAnchor.current = id;
    setActive(id);
    alignAnchor(id);
    writeAnchor(id, false);
  };

  useEffect(() => {
    if (requested === emittedQuery.current) { emittedQuery.current = undefined; return; }
    if (!requested) {
      pendingAnchor.current = null;
      setActive('log-masking');
      content.current?.closest('main.content')?.scrollTo({ top: 0, behavior: 'auto' });
      return;
    }
    const id = clusterSettingSections.includes(requested as ClusterSettingSection) ? requested as ClusterSettingSection : 'log-masking';
    pendingAnchor.current = id;
    setActive(id);
    alignAnchor(id);
  }, [requested, alignAnchor]);

  useEffect(() => {
    const container = content.current?.closest<HTMLElement>('main.content');
    const body = content.current;
    if (!container || !body) return;
    let frame = 0;
    const manualScroll = () => { pendingAnchor.current = null; };
    const onKey = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLElement && !target.closest('input, textarea, select, [contenteditable="true"]') && ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) manualScroll();
    };
    const onScroll = () => {
      if (pendingAnchor.current) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const top = container.getBoundingClientRect().top + directoryOffset(container) + 40;
        let current: ClusterSettingSection = 'log-masking';
        for (const id of clusterSettingSections) {
          if (sections.current[id] && sections.current[id]!.getBoundingClientRect().top <= top) current = id;
        }
        if (container.scrollTop + container.clientHeight >= container.scrollHeight - 4) current = clusterSettingSections[clusterSettingSections.length - 1];
        setActive(current);
        writeAnchor(current, true);
      });
    };
    const resize = new ResizeObserver(() => { if (pendingAnchor.current) alignAnchor(pendingAnchor.current); });
    resize.observe(body);
    if (compactDirectory.current) resize.observe(compactDirectory.current);
    container.addEventListener('wheel', manualScroll, { passive: true });
    container.addEventListener('touchstart', manualScroll, { passive: true });
    container.addEventListener('pointerdown', manualScroll);
    window.addEventListener('keydown', onKey);
    container.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      resize.disconnect(); cancelAnimationFrame(frame);
      container.removeEventListener('wheel', manualScroll);
      container.removeEventListener('touchstart', manualScroll);
      container.removeEventListener('pointerdown', manualScroll);
      window.removeEventListener('keydown', onKey);
      container.removeEventListener('scroll', onScroll);
    };
  }, [alignAnchor, writeAnchor, directoryOffset]);

  const adminOnly = !admin ? tr('需要平台管理员权限', 'Platform administrator access required') : undefined;
  const quotaOnly = !quotaRead ? tr('需要配额读取权限', 'Quota read access required') : undefined;
  const groups: SettingGroup[] = [
    { id: 'logs', title: tr('日志配置', 'Logging'), description: tr('管理敏感信息处理、日志详细程度和结构化审计字段。', 'Manage masking, verbosity and structured audit fields.'), items: [
      { id: 'log-masking', title: tr('日志脱敏', 'Log masking'), description: tr('通过匹配规则隐藏日志中的敏感信息，可设置替换内容、指纹和优先级。', 'Mask sensitive data using matching rules, replacements, fingerprints and priorities.'), unavailable: adminOnly, content: admin && <LogMaskingTab instanceId={instanceId} /> },
      { id: 'content-masking', title: tr('内容脱敏', 'Content masking'), description: tr('配置网页端展示内容的脱敏规则，仅影响用户看到的副本，不改历史文件和模型上下文。', 'Mask content shown in the web console without changing history files or model context.'), unavailable: adminOnly, content: admin && <ContentMaskingTab instanceId={instanceId} /> },
      { id: 'logging', title: tr('日志级别', 'Log levels'), description: tr('分别设置默认、控制台和各组件日志级别，按需调整排障信息量。', 'Set default, console and component log levels for troubleshooting.'), unavailable: adminOnly, content: admin && <LoggingTab instanceId={instanceId} /> },
      { id: 'audit-log', title: tr('高级审计日志', 'Advanced audit logging'), description: tr('配置结构化安全审计日志的字段与运行标识。', 'Configure structured security audit fields and runtime identifiers.'), unavailable: adminOnly, content: admin && <AuditLogTab instanceId={instanceId} /> },
    ] },
    { id: 'quotas', title: tr('配额管理', 'Quotas'), description: tr('按使用对象限制资源用量，策略和用量在同一配置区内查看。', 'Set usage limits by scope and inspect policies and usage in place.'), items: [
      // 定时任务配额 UI 暂隐藏：后端 cron-policy 仍保留，恢复时加回 cron-quota + CronPolicyTab
      { id: 'workspace-quota', title: tr('用户空间配额', 'Workspace quotas'), description: tr('按用户、组织或 Agent 范围设置空间容量、提醒阈值和使用上限。', 'Set capacity, warning thresholds and limits by user, organization or Agent scope.'), unavailable: quotaOnly || (!workspaceEnabled ? tr('用户空间配额未启用', 'Workspace quotas are disabled') : undefined), content: quotaRead && workspaceEnabled && <WorkspaceQuotaPanel instanceId={instanceId} /> },
      { id: 'team-quota', title: tr('团队配额', 'Team quotas'), description: tr('设置每用户、每组织的团队数量上限，以及每个团队的成员规模。', 'Limit teams per user or organization and members per team.'), unavailable: quotaOnly, content: quotaRead && <TeamQuotaPanel instanceId={instanceId} /> },
      { id: 'team-swarmflow', title: tr('Swarmflow 配置', 'Swarmflow quotas'), description: tr('按用户、组织或 Agent 范围设置 Swarmflow 的启用门禁与并发、预算上限；不配置时沿用引擎默认。', 'Set Swarmflow enablement gates and concurrency or budget caps by user, organization or Agent scope; engine defaults apply when unset.'), unavailable: quotaOnly, content: quotaRead && <SwarmflowPanel instanceId={instanceId} /> },
    ] },
    { id: 'other-config', title: tr('其他配置', 'Other'), description: tr('集群级杂项配置，与日志和配额无关的默认偏好等。', 'Cluster-level miscellaneous settings such as default preferences.'), items: [
      { id: 'other', title: tr('默认语言', 'Default language'), description: tr('设置用户面的默认界面语言，用户仍可自行切换。', 'Set the default interface language for the user console. Users can still choose their own language.'), unavailable: adminOnly, content: admin && <OtherConfigTab instanceId={instanceId} /> },
    ] },
  ];

  return <section className="cluster-settings" aria-label={tr('其他配置', 'Other settings')}>
    <div className="cluster-settings-layout">
      <label className="cluster-settings-compact-directory" ref={compactDirectory}><span>{tr('定位配置', 'Jump to setting')}</span><select className="select" value={active} onChange={event => locate(event.target.value as ClusterSettingSection)}>{groups.map(group => <optgroup key={group.id} label={group.title}>{group.items.map(item => <option key={item.id} value={item.id}>{item.title}{item.unavailable ? ` · ${item.unavailable}` : ''}</option>)}</optgroup>)}</select></label>
      <nav className="cluster-settings-directory" aria-label={tr('其他配置目录', 'Settings directory')}>{groups.map(group => <div className="cluster-settings-directory__group" key={group.id}><h3>{group.title}</h3>{group.items.map(item => <button key={item.id} className={`cluster-settings-directory__item ${active === item.id ? 'active' : ''}`} aria-current={active === item.id ? 'location' : undefined} aria-controls={`cluster-setting-${item.id}`} onClick={() => locate(item.id)}><span>{item.title}</span>{item.unavailable && <span className="cluster-settings-directory__status">{tr('受限', 'Restricted')}</span>}</button>)}</div>)}</nav>
      <div className="cluster-settings-scroll" role="region" aria-label={tr('配置内容', 'Settings content')}>
        <div className="cluster-settings-content" ref={content}>{groups.map(group => <div className="cluster-settings-group" key={group.id}>
          <header className="cluster-settings-group__header"><h3>{group.title}</h3><p>{group.description}</p></header>
          {group.items.map(item => <section id={`cluster-setting-${item.id}`} key={item.id} ref={node => { if (node) sections.current[item.id] = node; }} className="cluster-setting-card" aria-labelledby={`cluster-setting-title-${item.id}`}>
            <header className="cluster-setting-card__header"><div><h4 id={`cluster-setting-title-${item.id}`}>{item.title}</h4><p>{item.description}</p></div><span className={`tag ${item.unavailable ? '' : 'cluster-setting-card__badge'}`}>{item.unavailable || tr('独立保存', 'Save independently')}</span></header>
            <div className="cluster-setting-card__body">{item.unavailable ? <div className="cluster-settings-unavailable"><span aria-hidden="true">⊘</span><div><strong>{item.unavailable}</strong><p>{item.id === 'workspace-quota' && !workspaceEnabled ? tr('此集群环境尚未开启用户空间配额能力，团队配额可单独使用。', 'Workspace quotas are disabled for this environment. Team quotas remain independent.') : tr('请联系管理员确认当前账号的配置权限。', 'Ask an administrator about the required access.')}</p></div></div> : item.content}</div>
          </section>)}
        </div>)}</div>
      </div>
    </div>
  </section>;
}
