---
id: B_20261224_1117_agent-rpc-auth
title: 企业版 AgentServer HTTP 服务凭据自动配置
type: B
author: zhangfuzhi
author_email: zhangfuzhi2@huawei.com
modules: [deploy/jiuwenswarm-ee]
files:
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - deploy/jiuwenswarm-ee/tests/test_rpc_secret.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/subprocess_client.py
  - applications/agent_runtime/src/agent_runtime/spec_fields.py
  - deploy/jiuwenswarm-ee-lite/lib/services.sh
designs: []
design_note: 用户已确认以独立 Secret 修复默认 HTTP 部署，沿用部署工具的凭据生命周期。
---

# 企业版 AgentServer HTTP 服务凭据自动配置

关闭 mTLS 时，原先允许访问 8766 的工作负载可自行声明用户身份。仅增加模板变量无法覆盖已有管理面记录，也无法更新 OpenShift 跳过的工作负载。

部署工具在同一命名空间中创建或复用两个单键 Secret，并检查摘要是否匹配。Gateway 从 `jiuwenswarm-agent-rpc` 读取 `JIUWENSWARM_AGENT_RPC_TOKEN`。AgentServer 从 `jiuwenswarm-agent-rpc-verifier` 仅读取 `JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`。Runtime 通过 `AGENT_RUNTIME_AGENT_RPC_SECRET` 仅接收摘要 Secret 的名称。重建官方动态 Pod 时，Runtime 将旧的明文 Secret 引用替换为摘要引用。

OpenShift 使用 strategic merge patch 更新指定容器的环境变量。明文链路仍需隔离。存量 HTTP 部署先升级 Gateway 并检查凭据引用与滚动状态。引用计入官方动态模板的部署版本，配置同步时触发已有的排空机制。管理面已保存镜像需使用支持认证的版本。

Lite 启动脚本每次生成一份临时凭据。仅 Gateway 接收明文，Runtime 仅接收摘要并将其传给标准 AgentServer 子进程。自定义启动器保持环境隔离。

离线测试覆盖两份 Secret 的创建和复用、摘要不匹配、模板引用和补丁。凭据准备失败时，子进程负责报告具体错误，外层仅传递退出状态，避免重复上报失败摘要。摘要 Secret 缺少 data 时不打印 Python 堆栈。Pod 构建测试覆盖主容器引用去重与 sidecar 隔离。未在真实集群验证滚动升级。

## 升级与发布检查

部署默认容器 ID 由模板指纹派生。镜像核对通过命名空间和主容器关联检查管理面记录，不依赖原始 ID。历史模板也可能触发告警，需结合 full 在役 Pod 的镜像与 Secret 引用判断。HTTP 模式下 Gateway 新版就绪路径为 /api/v1/health/agent-rpc，检查凭据可用性。后端升级前核对该路径、镜像、凭据引用与 Deployment 就绪状态。启用 AGENTSERVER_NETWORK_POLICY_ENABLED 后部署两种 AgentServer 选择器的策略，默认关闭。

真镜像播种与压测会创建或复用调用方和摘要两个 Secret。控制面脚本仅向 Runtime 下发摘要 Secret 引用。已离线验证策略选择器、镜像漂移、降级阻断及脚本模板，仍需隔离集群的真实镜像放行测试。

## 存量 full 集群的凭据滚动

滚动升级可能没有触发管理面的离线转在线事件。仅重建路由快照时，新请求按新指纹申请 Pod，暖池仍按 Redis 旧指纹补位和回收。旧热备可能受最低空闲数保护，已登记但离开候选集的旧 Pod 还可能持续阻塞涉及该 scope 的配置变更。

Runtime 启动时按本地已提交模板更新官方 AgentServer 暖池并摘除旧候选，不依赖下一次管理面同步。排空窗口内保留原会话亲和，过窗后旧 Pod 可被回收。若已保存镜像过旧，仍须在管理面更新镜像并同步。部署审计超时预算应覆盖 session_ttl、回收周期和镜像启动时间。

离线回归在 Lua 和无 Lua 模式覆盖旧空闲 Pod、在途会话、热备补位、排空回收及随后配置同步。另验证配置锁竞争、非 full 模式隔离和启动失败清理。

## 部署终态

管理面依据部署进程退出码判定成功。full 模式部署 Runtime 后，agent_rpc_audit 阶段等待非 Terminating（无 deletionTimestamp）的在役 Pod 镜像和凭据引用符合预期。超过 AGENT_RPC_AUDIT_TIMEOUT_SECS（未设置时取 WAIT_TIMEOUT_SECS，默认 300 秒）或无法读取有效清单时，部署工具通过 error 输出失败摘要并以非零状态退出。历史模板差异或暂无在役 Pod 仅提示。离线测试覆盖滚动收敛、Terminating 排除、独立超时预算、超时、查询失败、空清单以及其他部署模式跳过检查。
