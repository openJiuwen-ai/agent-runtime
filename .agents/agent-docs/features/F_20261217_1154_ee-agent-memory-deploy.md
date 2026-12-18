---
id: F_20261217_1154_ee-agent-memory-deploy
title: JiuwenSwarm 企业版随产品部署 Agent Memory
type: F
author: xy3pe
author_email: xy3.peng@icloud.com
modules: [deploy, manager, applications/agent_runtime/session_manager]
files:
  - applications/agent_runtime/src/agent_runtime/session_manager/handlers.py
  - applications/agent_runtime/src/agent_runtime/session_manager/memory_keys.py
  - applications/agent_runtime/tests/integration/test_route_flow.py
  - deploy/jiuwenswarm-ee/.env.example
  - deploy/jiuwenswarm-ee/args_handler.sh
  - deploy/jiuwenswarm-ee/component_handler.sh
  - deploy/jiuwenswarm-ee/deploy.sh
  - deploy/jiuwenswarm-ee/deploy_handler.sh
  - deploy/jiuwenswarm-ee/global_vars.sh
  - deploy/jiuwenswarm-ee/k8s_handler.sh
  - deploy/jiuwenswarm-ee/template_handler.sh
  - deploy/jiuwenswarm-ee/templates/agent-memory.template.yaml
  - applications/manager/manager_server/src/manager_server/core/deployment/env_builder.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_deploy_tool_programmatic.py
designs: []
design_note: 按已确认的单副本方案复用产品面组件编排和 Manager 部署参数传递机制，不引入新的调度协议、配置表或页面。
created: 2026-12-17
---

# JiuwenSwarm 企业版随产品部署 Agent Memory

## 范围与取舍

- 以产品命名空间为部署边界，每个业务集群使用独立命名空间。指定 `AGENT_MEMORY_IMAGE` 时，默认产品部署先创建内部 Service 和单副本 StatefulSet，等待就绪后再启动 Runtime 或 AgentServer。镜像留空兼容存量部署。部署管理套件不会额外创建记忆服务。
- 配置镜像后，单独部署 Runtime 或 AgentServer 时按目标命名空间探测记忆服务的 StatefulSet、Service 和密钥 PVC。三者齐全则复用，返回 404 时将 Agent Memory 排在调用方之前部署，其他异常中止部署。离线渲染直接包含记忆服务清单。
- 单写实例使用独立 RWO PVC 挂载到 `/app/agent-memory/data`，卸载保留 PVC。Kubernetes 复用工作负载权限注入，开发模式也使用 UID/GID 和 `fsGroup` 1000。OpenShift 由 SCC 分配身份。修正 kubectl 失败分支移动临时文件覆盖响应目标的问题，保证探测失败不会替换 `/dev/null`。
- Manager 只透传镜像和卷大小。镜像内置 `echo`、`keyword` 和 64 维 `hashing`，默认启动时生成本地鉴权配置，不调用外部模型。部署模板为 AgentServer 注入外部记忆开关、地址及凭据目录。
- StatefulSet 只读挂载节点的 `/tmp/agent-memory-config.yml`。镜像启动脚本把非空配置原样复制到容器内 `/app/agent-memory/config/config.yml`，文件缺失时由 `FileOrCreate` 创建空文件并使用默认配置。配置不写入数据卷，部署工具不需要向 Pod 传输文件。
- 该方案替代原先通过初始化容器向 PVC 写入配置的做法。节点间不再自动共享配置，调度到其他节点时使用该节点的文件。同一节点上的多个实例共享此路径。集群需允许该只读 hostPath，文件更新后须重建 Pod。

- 单节点新增 16Mi RWO 凭据卷。Runtime 只读挂载 issuer 子目录，full/routing 的路由成功后向 Unix 套接字提交三元组，等待签发完成后返回。状态异常或超时不影响原路由。Agent Memory 单写签发普通用户密钥并持久化，AgentServer 挂载只读，沙箱不挂载。此流程不依赖 Manager 下发用户名单，off 模式没有首次路由触发点。

## 验证与限制

- Linux ARM64 上 Manager 部署工具和环境参数两组测试共 58 项通过。部署用例校验单文件只读挂载、独立数据卷和无初始化容器。移除依赖旧文件传输流程的测试。
- 单独部署依赖修复后，在 Linux ARM64 重跑 Manager 部署工具与环境参数测试，65 项通过。另用模拟 Kubernetes 响应验证 12 个 CLI 场景，覆盖单独部署、已有资源复用、资源缺失、权限或网络异常、显式指定记忆服务、未配置镜像、无关组件和离线渲染。此次未重新部署真实集群。
- 本地 K3s 业务命名空间使用新镜像，验证节点文件缺失、非空覆盖、移除文件后重建三种场景。节点文件缺失时自动创建 0 字节文件，服务使用内置配置。覆盖时源文件只读，容器内副本独立、逐字节一致且权限为 0600。
- 本机全新 K3s 临时命名空间使用正式模板，单节点 local-path 存储。一个 Runtime 客户端、三个加载已合入 !12597 租户读取代码的探针 Pod 验证首次路由并发申请、租户隔离、跨 Pod 文档读取及跨会话搜索。记忆 Pod 重建后，在下一次申请前即可用原密钥读取文档。再次路由后密钥指纹与修改时间未变。
- 依赖 [agent-memory !679](https://gitcode.com/openJiuwen/agent-memory/pull/679)。未执行真实用户 Web 端全链路回归、多节点、OpenShift、外部模型和完整产品升级验证。
