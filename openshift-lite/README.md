# OCP Lite 平台策略安装指南

本目录提供 JiuwenSwarm Lite 沙箱在 OpenShift Container Platform（OCP）上启用专用 SELinux 类型和 Localhost seccomp 配置所需的全部平台侧材料。所有内容都在代码仓中，安装、验证和回退均由本目录脚本完成，无需在集群上手工创建资源或策略。

## 文件清单

- `ocp-lite-security.yaml`：ServiceAccount、Role、RoleBinding 和专用 SCC。
- `jiuwenbox-lite.cil`：专用 SELinux 域 `jiuwenbox_lite.process` 的策略模块。
- `jiuwenbox-lite.json`：节点本地 seccomp profile，文件名为 `jiuwenbox-lite.json`。
- `install.sh`：把上述资源应用到集群，并在所有 worker 节点安装 SELinux 模块和 seccomp profile。
- `verify.sh`：检查集群资源和节点文件是否已生效。
- `rollback.sh`：删除集群资源并卸载节点上的策略和 profile。

## 前置条件

- 已安装 `oc`，并以具有 cluster-admin 权限的账号登录目标 OCP 集群。
- 目标 Worker 节点使用 RHCOS 或兼容系统，SELinux 处于 `Enforcing`，并且允许安装 SELinux 模块。
- 应用部署包来自本代码仓的对应分支，且 Runtime 镜像包含以下变量支持：`JIUWENBOX_LITE_SELINUX_TYPE`、`JIUWENBOX_LITE_SECCOMP_LOCALHOST`、`AGENT_RUNTIME_LITE_APPROVED_IMAGE`。
- 本指南只准备平台侧条件；应用侧配置见下文。

## 安装

在代码仓根目录执行：

```bash
export NAMESPACE=jiuwenswarm
./openshift-lite/install.sh "$NAMESPACE"
```

`install.sh` 会完成三件事：

1. 把 `ocp-lite-security.yaml` 中的 `<<NAMESPACE>>` 替换为 `NAMESPACE` 后执行 `oc apply`。
2. 通过 `oc debug node/<worker>` 在每个 Worker 节点安装 `jiuwenbox_lite` SELinux 模块。
3. 把 `jiuwenbox-lite.json` 放到每个 Worker 的 `/var/lib/kubelet/seccomp/jiuwenbox-lite.json`。

脚本会根据 `node-role.kubernetes.io/worker` 标签自动遍历节点。若生产环境只让部分节点承载会话 Pod，请在调度侧限制范围，并保证这些节点全部完成安装。

## 应用侧配置

在部署包的 `.env.custom` 中设置：

```bash
CLUSTER_TYPE=openshift
SANDBOX_TYPE=jiuwenbox-lite
JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite.process
JIUWENBOX_LITE_SECCOMP_LOCALHOST=jiuwenbox-lite.json
```

然后执行原有标准部署命令。两个新变量必须同时设置：只设置 seccomp 文件名会被部署脚本拒绝。SELinux 类型必须与本目录 CIL 模块定义的类型一致；seccomp 文件名必须与节点上实际安装的文件名一致。

`AGENT_RUNTIME_LITE_APPROVED_IMAGE` 由部署脚本根据当前批准的 JiuwenBox 镜像自动注入，无需手工修改。

## 验证

```bash
./openshift-lite/verify.sh "$NAMESPACE"
```

验证内容包括：专用 SCC 是否存在、SCC 是否放行 `localhost/jiuwenbox-lite.json`、RoleBinding 是否把 SCC 使用权限授予 Runtime 服务账号和 Lite 服务账号、每个 Worker 是否加载了 `jiuwenbox_lite` 模块、节点 seccomp profile 的 SHA-256 是否与仓库文件一致。

集群侧验证通过后，再用真实业务链路新建会话并执行工具命令，确认会话 Pod 使用专用 SCC、sidecar 使用 `jiuwenbox_lite.process` 和 `Localhost` seccomp。

## 回退

```bash
./openshift-lite/rollback.sh "$NAMESPACE"
```

回退会删除本目录创建的集群资源，卸载 `jiuwenbox_lite` SELinux 模块，并删除节点上的 seccomp profile。回退后请把应用侧两个新变量清空，否则新 Pod 会因缺少平台策略而无法创建或启动。

## 策略内容说明

- SELinux 模块以 `container` 基础域为起点，补充 bwrap / Enclio 实测需要的 tmpfs remount、devpts mount/open、oldroot unmount、loopback netlink 配置，以及本地代理和外向连接的端口权限。
- seccomp profile 以默认允许为基线，保留对危险系统调用的显式拒绝，并精确放行 bwrap 创建 user namespace 所需的 `clone` 参数和 `unshare(CLONE_NEWUSER)`。
- 如需替换为安全团队批准的更严格 profile，请保持文件名 `jiuwenbox-lite.json` 不变，或同时修改应用侧 `JIUWENBOX_LITE_SECCOMP_LOCALHOST` 与本目录脚本中的路径。
