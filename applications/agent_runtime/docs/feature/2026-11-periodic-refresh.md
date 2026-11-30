# 定期强制刷新（AGENT_RUNTIME_PERIODIC_REFRESH_TIME）

- 日期：2026-11-28（多时刻支持 2026-11-29）
- 涉及模块：session_manager / main / 测试 / 部署 / 文档

## 背景与动机

AgentServer 长跑存在内存残留累积（历史会话态/缓存），需要按天定期做一轮
全量重建来复位。重建机制不新造：直接复用 manager 下发配置后 runtime 触发
agentserver 重建的那条链路——`ConfigStore.config_refresh`（无载荷强制刷新：
全 scope 代次 +1、老 Pod 即刻退出候选集不接新会话、存量会话排空后回收、
autoscale 按 min_idle 重建新 Pod）。缺的只是**定时触发器**。

（命名口径：对内对外统一叫「定期强制刷新/定期重建」，只描述机制与周期，
不点明触发时刻的运营意图。）

## 方案

- 新增单 leader 后台 job `periodic_refresh`（`create_single_leader_job`，
  tick 级选主，60s 一拍——多副本/单副本每拍全局只有一个执行者），到点
  判定后调用 `config_store.config_refresh(None)`，与 HTTP 端点
  `POST /api/session/config_refresh` 同一入口、共用 `lock:config_sync`
  串行（忙 → 409 语义一致）。
- 触发时刻 `AGENT_RUNTIME_PERIODIC_REFRESH_TIME`（触发时区墙钟；空/off
  = 禁用，默认禁用——每日全量重建是部署方显式选择的行为，不默认生效）。
  **支持每日多个时刻**：逗号分隔列表（如 `01:00,13:00`——凌晨一点与中午
  一点各一轮）；解析归一化为零填充、去重、升序。**非法值（列表中任一条
  坏，含空段）启动 raise**（不走 `_env_int` 的静默回退：时刻配错被吞
  = 运维以为已生效而实际从不触发）。
- 多时刻语义：**每个时刻独立持有「今日已执行」标记**（Redis HASH
  `{session_manager}:periodic_refresh:runs`，field=`HH:MM`，value=ISO 日期，
  TTL 2 天）——01:00 执行过不影响 13:00 照常执行；标记跨副本/跨进程重启
  共享（tick 级选主的 leader 可能逐拍漂移、runtime 自身也可能触发窗口内
  重启，内存态都会重复触发；Redis 标记对两者免疫）。**成功才落标记**
  （忙/失败不落），窗口内逐拍重试。**单拍至多执行一次**（升序首个到点
  未执行的时刻；其余时刻由后续拍在各自窗口内触发）——两时刻配得很近时
  后到者会撞上前者日落的排空（409 忙）而逐拍重试。
- 时区 `AGENT_RUNTIME_PERIODIC_REFRESH_TZ`，默认 Asia/Shanghai（与 gateway
  cron 的缺省口径一致）。`local`（容器墙钟）/`UTC` 零依赖；IANA 名走
  `zoneinfo`——**镜像缺 tzdata 时**（python:3.11-slim 基础无 tzdata）默认
  时区退固定 UTC+8（该时区无夏令时，二者常年等价，留 WARNING），其余
  IANA 名 raise（静默换时区会让触发点整体漂移）。
- 容忍窗口 `PERIODIC_REFRESH_MAX_DELAY_SEC = 3600`：**按时刻独立计算**——
  忙（上一轮日落的 Pod 还在排空等待回收，或并发 config_sync 在飞）或失败
  时该时刻后 1h 内逐分钟重试；超窗放弃该时刻当日执行并记一条 WARNING
  （每 (归属日, 时刻) 至多一条）——远离计划时刻的全量重建弊大于利，触发
  窗口本身过了就不事后补枪（runtime 若整个窗口不在=升级/宕机，也不会
  晚触发）。**窗口按归属日计算**（2026-11-29 检视修正）：23:00 后的时刻
  其 1h 窗口跨零点，重试归属前一日（fire_at 归属日 = 触发时刻所在日，
  标记/告警/忙重试去重的日期键统一用它）——修复前 `now.replace()` 在
  当前日期重建 fire_at，跨零点后 `now < fire_at` 直接跳过，重试窗口被
  静默截断且无告警；若标记误用 now 的日期还会把次日自己的触发误判
  「已执行」固化成隔天漏跑。
- 常量不做 env：窗口与 tick 间隔无现场调参需求（有需求再开，与
  health-probe 文档的「遗留」同纪律）。

被否方案：

- runtime 内不起 job、由 manager 定时回调 HTTP 端点——把「runtime 自身
  的运维节奏」外挂到 manager 的可用性上，且多一套跨服务定时配置；本
  feature 的选主/标记/日志 runtime 内自洽。
- 起独立 asyncio task 而非 single leader job——绕开现有 job 框架的选主
  与生命周期管理，多副本下无互斥。
- 多时刻共用单标记（field 无时刻维度）——01:00 执行后 13:00 会被判
  「今日已执行」而静默跳过，多时刻形同虚设。
- 标记沿用单值 STRING 键——多时刻须改 HASH；直接换键名
  （`last_run` → `runs`）避免与存量 STRING 键类型冲突（WRONGTYPE），
  旧键自然过期。

## 实现

- `session_manager/periodic_refresh.py`（新）：`PeriodicRefresher`
  （`refresh_once` on_tick 形态，逐时刻判定循环）+ `resolve_tz` +
  `_parse_slots` / `_slot_label` + 常量（`PERIODIC_REFRESH_INTERVAL_SEC=60` /
  `PERIODIC_REFRESH_MAX_DELAY_SEC=3600`）。
- `session_manager/state.py`：`SMKeys.periodic_refresh_runs()`（HASH 键名
  出口纪律，同 `lock_config_sync` 模式）。
- `config.py`：`_env_periodic_time`（逗号列表严格校验 + 归一化）+ 字段
  `periodic_refresh_time` / `periodic_refresh_tz`。
- `main.py`：`_bind_modules` 构造（禁用时构造不解析时区）；`_build_jobs`
  按配置追加 job（默认不注册）；`TICK_TIMEOUTS["periodic_refresh"]=300`；
  `_job_intervals`；启动日志一行（`periodic refresh: disabled|trigger=…`，
  trigger 含完整时刻列表）。
- `visualization_api.py`：`/visualization/overview` config 摘要加两字段。
- 部署：`deploy/agent_runtime.template.yaml` 两个渲染项 +
  `deploy/agent_runtime.env.example`（空=禁用）+ `agent_runtime.server.env.example`。

## 验证

- 单测 `tests/session_manager/test_periodic_refresh.py`（18 用例）：到点前
  不触发（**守卫路径真实执行**，检视修正前该用例误走超窗分支） / 到点
  一次+同日幂等 / 标记跨实例（选主漂移、进程重启）共享 / 换日再触发 /
  **多时刻各自独立触发（01:00 与 13:00 互不影响）** / **两时刻同拍都在
  窗口 → 单拍只执行首个、另一时刻下拍补上** / **标记按时刻隔离** /
  409 忙不落标记且窗口内重试 / 非忙异常同样不落标记 / **单时刻超窗放弃
  而另一时刻仍在窗口照常触发** / 超窗放弃当次（一条 WARNING）且次日恢复
  / 成功后超窗无告警 / 禁用恒空转 / 时区解析（local、UTC、Asia/Shanghai
  缺 tzdata 退 +8 的冬夏等价断言、未知时区 raise）/ main 装配（默认不
  注册、多时刻配置后注册）/ **跨零点窗口延续（23:45 失败 → 00:10 重试
  成功、标记归属前一日、当日自身触发不被误拦）** / **跨零点超窗告警
  （00:50 → 零调用 + 归属前一日的 WARNING，静默漏跑的回归锚点）**。
- 检视配套降噪（2026-11-29，MR !865 检视意见）：忙重试每 (归属日, 时刻)
  首次 WARNING、后续 DEBUG（1h 窗口 ~60 拍 + 多副本 leader 漂移）；超窗
  去重集合按归属日清理（长跑进程防无界累积）。
- 单测 `tests/test_config.py`（+11）：默认禁用 / 合法单值 / `off` /
  **多时刻列表归一化（排序+零填充）/ 空白容忍+去重 / 4 种列表非法形态
  raise（`01:00,24:00`、`01:00,ab:cd`、尾逗号、空段）** / 5 种单值非法
  形态 raise / tz 覆盖。
- 全量 664 passed / 9 skipped；仅存的 2 个 FAILED
  （test_link_material_sync / test_link_profile_runtime）为存量问题
  （测试自生成证书在本机 OpenSSL 下 `Missing Authority Key Identifier`），
  stash 改动后复跑同样失败，与本次无关。
- 113 实测（单时刻形态）：部署后 20:52:00 整触发
  `scopes_refreshed=1 pods_sunset=1`（代次 7），新 Pod 27s 内 3/3 Ready，
  老 Pod 60s 排空窗口后回收，网关真实流量（user01 web 会话）落新 Pod
  `outcome=reuse` + touch 200，Redis 标记当日防重跑——链路全绿。
  （附：kubectl exec 的进程对容器内服务的 HTTP 调用在 113 上被断连，
  未动的 agentserver Pod 同样复现——环境存量现象，与本 feature 无关，
  跨 Pod 流量不受影响。）

## 影响面

- 行为：默认禁用，存量部署升级零变化（不注册 job、不解析时区、不加键）。
- **存量部署升级注意**（走 render_and_apply.sh 的环境）：部署模板新增
  `<<AGENT_RUNTIME_PERIODIC_REFRESH_TIME>>`/`<<AGENT_RUNTIME_PERIODIC_REFRESH_TZ>>`
  占位符，实际 env 文件（deploy/agent_runtime.env，不入库）缺变量时
  渲染后残留 `<<` 会 fail-fast——升级前补两行（`= ` 空值禁用 /
  `=Asia/Shanghai`）。
- 旧标记键 `{session_manager}:periodic_refresh:last_run`（单值 STRING）随
  新版换成 `runs` HASH：旧键 TTL 2 天自然过期，无需迁移；升级当天首轮
  触发会因新标记为空而正常执行（不因旧标记漏触发——键名已换）。
- tzdata：不新增依赖。默认时区 Asia/Shanghai 在缺 tzdata 镜像上自动退
  固定 UTC+8；确需其它 IANA 时区的镜像须自带 tzdata（或用 local/UTC）。
- spec 同步：service-core.md env 表。
- 重建语义（对运维的口径）：每个触发时刻 = 一轮**优雅滚动重建**——新
  Pod 按 min_idle 先补位，老 Pod 即刻不接新会话、存量会话自然排空后
  回收；有长会话的 Pod 会活到会话结束，不是同一秒全量换血。

## 遗留（备档未启用）

- 内存水位触发（Pod 单独日落：超阈值 → 不接新会话 → 排空 → 回收）已
  完整实现并本地验证（686 用例时代），因现场决策暂不启用而整体摘除；
  代码与测试备份于仓库 `_113_periodic_test/memory-feature-backup/`
  （12 文件），含 metrics.k8s.io RBAC 需求与降级设计。恢复时按备份
  对照补回（涉及 k8s.py / RM state / SM facade / sweeper / config /
  main / vis 七文件 + 两测试文件 + 部署模板 metrics 规则）。
