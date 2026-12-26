---
id: S_01_lite-user-plane-view-contract
title: "lite 部署工具与用户面 Catalog 的视图契约(强耦合)"
type: S
author: caoyuzhe
modules:
  - deploy
  - jiuwenswarm/channels/web/enterprise_web_server
files:
  - run/repos/jiuwenswarm/jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py
  - applications/manager/manager_server/src/manager_server/core/user_console/shared_views.py
  - deploy/jiuwenswarm-ee-lite/tools/e2e_check.py
created: 2026-12-15
---

# S_01 lite 部署工具与用户面 Catalog 的视图契约(强耦合)

## 契约

用户面后端(`jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py`
的 `Catalog` 类)按 **SQLAlchemy Table 列名**读取 SQLite 视图。管理面启动时由
`manager_server/core/user_console/shared_views.py` 的 `create_views` 统一
供应这批视图。两侧列集合必须完全一致:

```
Catalog.tables() 的每个 Table 的列名集合 == manager.db 中同名视图的实际列集合
```

**任何一侧变化而另一侧未同步,用户面后端 `/ready` 即 503**(视图案
`no such column`),用户面整体不可用。

## 视图清单与当前列

| 视图 | 列(来自 Catalog 定义) |
|---|---|
| user_access_instance | cluster_id, cluster_name, gateway_http, gateway_ws |
| user_access_instance_grant | cluster_id, subject_type, subject_id, login_policy, enabled, expires_at |
| user_access_agent_resource | cluster_id, resource_id, resource_name, match_expr, enabled, expires_at, ref_template_id, upload_local_skill, allow_custom_connector, allow_skill_publish, upload_local_expert |
| user_access_agent_definition | agent_config_template_id, runtime_template_id, agent_name |

| user_access_instance_service_resource | cluster_id, resource_id, ref_template_id, priority, match_expr, enabled, expires_at |

管理面视图包含 `upload_local_expert` 列，Lite 部署需使用声明该列的配套 Catalog。仅当模板数据中的同名字段为 JSON 布尔值 true 时允许上传；缺失、未绑定模板、字符串 "true" 和数值 1 均不授权。

(user_access_agent_definition 的 Table 定义仍在 Catalog 类中,但已不在
`tables()` 契约校验范围——视图存在但 Catalog 不再直查,列变化不触发本契约)

其余已知的强耦合点(改这些同样要同步部署工具):

| 上游变化 | 部署工具受影响处 |
|---|---|
| `enterprise_backend`/`enterprise_catalog` 模块路径迁移(如 12-15 迁入 enterprise_web_server/ 子包) | services.sh 的 spawn 命令、tools/e2e_check.py 的 import |
| `locale.get_conf` 的 preferred_language 解析链(用户行→__default__→yaml→en) | seed 的 user_preference 兜底行、前端语言 |
| gateway 库 `cluster_identity` 表(用户面准入的实例身份) | seed 的直写段(上游 manager 推送实现后可删) |
| 用户面 WS 准入的 cookie 名(jiuwenclaw_id→cluster_id) | chat_ws/e2e 的 Cookie 构造 |

## 变更协议

1. 变更 Catalog 列时同步管理面的 `shared_views.py`，保持 SQLite 和服务端数据库的列定义一致。
2. 变更共享视图后执行 `./deploy.sh verify`，核对管理面视图与当前 Catalog 的列集合。
3. **视图案 no such column / ready 503 的排查入口**:
   `tools/e2e_check.py` 的 ⓪ 项输出会列出缺失列名;历史判别手法见
   `.agents/agent-docs/features/F_20261209_1825_jiuwenswarm-ee-lite-deploy.md`。

## 校验工具

`./deploy.sh verify` 的断言 ⓪(tools/e2e_check.py)做逐表列集合比对:
预期列来自 Catalog 类(导入真实代码,不维护副本),实际列来自 manager.db
视图的 PRAGMA。缺列/多列均 FAIL 并打印差异明细。

## 部署工具的依赖原则(2026-12-15 定案)

各仓 venv **只使用各自 pyproject/uv.lock 定义的依赖**。部署工具不做任何
跨仓顶升/补偿(历史上做过的 agent-gateway/foundation/openjiuwen/tzdata
顶升已全部移除)——上游 tip 代码与自身 lock 不一致(缺模块/缺列)属于
上游 bug,必须在上游仓库修复(升级 lock 或修正 import)。部署工具只负责
把失败信息完整暴露:chat.error/日志转储会带出缺失模块名。
当前已知未修的上游不一致:jiuwenswarm tip import
`openjiuwen.core.extension.install_state`,而其 lock 钉的 agent-core
(eabf25530)无该模块 → WORKER_CLOSED;修法 = jiuwenswarm 仓升级
agent-core lock(如 c08d6f8a,与 gateway venv 一致)。
