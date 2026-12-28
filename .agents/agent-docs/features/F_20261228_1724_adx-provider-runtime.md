---
id: F_20261228_1724_adx-provider-runtime
title: Runtime ADX Provider（AdxPodClient）
type: F
author: neatline
author_email: fuyipeng3@huawei.com
modules:
  - applications/agent_runtime/resource_manager
files:
  - applications/agent_runtime/src/agent_runtime/config.py
  - applications/agent_runtime/src/agent_runtime/main.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/orchestrator.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/sweeper.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/adx_client.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/models.py
  - applications/agent_runtime/tests/resource_manager/test_adx_client.py
  - .agents/agent-docs/specs/agent_runtime/adx-provider.md
designs: []
design_note: "沿用资源管理器的 K8sPodClient 契约，具体行为见 adx-provider 规格。"
---

# Runtime ADX Provider（AdxPodClient）

## 关联依据

[ADX Provider 规格](../specs/agent_runtime/adx-provider.md) 约定 Environment 创建、归属、探活、挂载及释放行为。
[资源管理器](../specs/agent_runtime/resource-manager.md) 负责实例注册与回收。

## 实际实现与开发决策

- 通过 `AGENT_RUNTIME_DEPLOY_MODE=adx` 显式启用。沿用会话分配与资源池，注册 Environment ID 和含实例、端口的完整 SSE URL。入口凭据仅由使用方从可信配置读取。
- 创建请求重试沿用名称和请求 ID。仅接受可确认由本次创建且已就绪的实例。结果不明时记录身份供对账，避免误删。释放实例后保留目录卷。
- 按规范化模板校验安全上下文。拒绝无法等价转换的字段。卷映射和临时工作目录由部署方显式配置。
- 按需创建和预热共用 RPC 校验配置。仅从受信的只读投影解析校验摘要，拒绝向 AgentServer 注入 Gateway 原始令牌。
- 管理面确认实例状态后再探活，跳过暂停实例。入口错误和传输异常交由巡检重试，避免累计为应用故障。

## 与设计的偏差

公开实例列表缺少可靠的归属标签，ADX 模式拒绝批量清理。临时目录通过显式配置的工作目录创建，部署时需单独核对内容和写权限。

## 实际执行与证据

在 `applications/agent_runtime` 下使用 Python 3.11 运行测试。基线为 `9ab1d31d`。

| 命令 | 结果 |
|---|---|
| `python -m pytest tests/resource_manager/test_adx_client.py` | 143 通过 |
| `python -m pytest tests/resource_manager tests/test_config.py tests/test_main_lifecycle.py` | 357 通过 |
| `python -m pytest tests` | 1017 通过，4 失败 |

## 验证结论

聚焦回归覆盖部署、重试、注册失败清理、卷映射、投影边界和探活分类。全量失败涉及无 Lua 路由并发、外部供给池复用两项和可视化任务数。相同环境下未修改基线可复现这四项。

## 已知遗留

- 测试使用模拟管理面和入口，企业版实际授权、会话映射与卷持久化需要联调验证。
- 创建结果不明时需按请求身份对账。多节点本地卷重建依赖平台提供持久节点绑定。
