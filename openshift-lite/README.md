# OCP Lite 平台策略安装指南

本目录提供 JiuwenSwarm Lite 沙箱在 OpenShift Container Platform（OCP）上启用专用 SELinux 类型和 Localhost seccomp 配置所需的全部平台侧材料。所有内容都在代码仓中，安装、验证和回退均由本目录脚本完成，无需在集群上手工创建资源或策略。

## 文件清单

- `ocp-lite-security.yaml`：ServiceAccount、Role、RoleBinding 和专用 SCC。
- `jiuwenbox-lite.cil`：专用 SELinux 域 `jiuwenbox_lite.process` 的策略模块。内容来自在 RHCOS + SELinux Enforcing 的 OCP worker 上通过 Enclio 测试套件（306 通过 / 0 失败）的实测模块，仅将 block 名改为产品命名，策略规则逐条保持一致。
- `jiuwenbox-lite.json`：节点本地 seccomp profile，文件名为 `jiuwenbox-lite.json`。内容为该 worker 上实测通过的完整 profile（基于 ARM64 RuntimeDefault 导出，默认 `SCMP_ACT_ERRNO`，30 条规则组），不是简化版。
- `install.sh`：把上述资源应用到集群，并在所有 worker 节点安装 SELinux 模块和 seccomp profile。
- `verify.sh`：检查集群资源和节点文件是否已生效。
- `rollback.sh`：删除集群资源并卸载节点上的策略和 profile。
- `evidence/`：复核材料，不参与安装。`enclio-baseline.json` 是实测 worker 导出的 `RuntimeDefault` 基线，`enclio-additions.json` 是实测时整理的增量清单，用于核对 `jiuwenbox-lite.json` 相对基线到底改了什么。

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

- SELinux 模块定义一个专用抽象基础域（含 `domain`、`container_domain`、`svirt_sandbox_domain`、`mcs_constrained_type` 属性及 socket/proc/cpu_online/key 基础权限），再补充 bwrap / Enclio 实测需要的 tmpfs remount、devpts mount/open、oldroot unmount、loopback netlink 配置，以及本地代理和外向连接的端口权限。该模块以实测通过的 `suite-fixed.cil` 为准，仅将 block 名从测试命名改为 `jiuwenbox_lite`。
- seccomp profile 以该 worker 的 `RuntimeDefault` 为基线，默认动作为 `SCMP_ACT_ERRNO`（errno 38），包含 30 条规则组：显式拒绝一组危险系统调用、放行常规系统调用白名单，并精确放行 bwrap 创建 user namespace 所需的 `clone` 参数、`unshare(CLONE_NEWUSER)`、`personality`、`prctl(PR_SET_NO_NEW_PRIVS)` 和 socket 规则。该 profile 指定 `SCMP_ARCH_AARCH64` / `SCMP_ARCH_ARM`，仅适用于 ARM64 节点。
- 该 profile 与实测 worker 节点文件 SHA-256 一致；如有替换，请保持文件名 `jiuwenbox-lite.json` 不变，或同时修改应用侧 `JIUWENBOX_LITE_SECCOMP_LOCALHOST` 与本目录脚本中的路径。若目标节点不是 ARM64，需按该架构重新导出 `RuntimeDefault` 并复核参数级规则。

### 哪些是基线自带，哪些是我们新增

两个文件都尽量复用平台已有基线，只在上面加必要权限。评审时可按下面的边界快速定位改动。

**SELinux CIL（`jiuwenbox-lite.cil`）**

- **基线/域定义部分**：`jiuwenbox_lite_base` 抽象块（第 6–19 行）来自实测模块的专用域基础定义，声明 `process`、`socket` 类型，`system_r` 角色，以及 `domain`、`container_domain`、`svirt_sandbox_domain`、`mcs_constrained_type`、`file_type` 属性，并给出 socket、proc、cpu_online、container_runtime key 的基础权限。它没有继承 `container` 域，权限面比通用容器域更小。
- **我们新增的 13 条**：`jiuwenbox_lite` 块内（第 23–35 行）的 `typetransition` / `allow process …` 规则，是 bwrap 在 OCP 上实测需要的增量：tmpfs 下新建目录/文件选用 `container_file_t`、tmpfs remount、旧根 unmount、devpts mount/open、loopback netlink 配置、本地代理端口与出站连接权限。这 13 条是本次策略的核心改动。

**seccomp（`jiuwenbox-lite.json`）**

- **基线部分**：文件的 26 条原始规则组来自该 ARM64 worker 的 `RuntimeDefault`（默认 `SCMP_ACT_ERRNO`，errno 38），包括危险系统调用拒绝表、常规调用放行白名单、`personality`/`socket` 参数规则、架构声明。成品的 30 条规则组里有 25 条与基线逐字节一致，这部分不是我们写的。
- **我们做的两处改动**（对照基线文件精确比对得出）：
  1. **删除 1 条**：基线里禁止 `clone` 带 namespace flags 的规则（`SCMP_CMP_MASKED_EQ`，掩码包含 `CLONE_NEWNS/NEWUTS/NEWIPC/NEWUSER/NEWPID/NEWNET/NEWCGROUP`）被移除，否则 bwrap 建 user namespace 会在 seccomp 阶段就被拒绝。
  2. **新增 5 条**：`clone` 放行两个实测参数值 `0x3c020011`（1006764049）和 `0x7c020011`（2080505873）、`unshare` 放行 `CLONE_NEWUSER`（`0x10000000`）、`chroot`/`mount`/`mount_setattr`/`pivot_root`/`umount2` 放行、`prctl` 放行 `PR_SET_NO_NEW_PRIVS`（24）。这 5 条与同事实测时整理的增量清单一一对应。
- 换句话说，seccomp 的 739 行里真正由我们改动的只有“删 1 条 + 加 5 条”，其余都是平台基线；写成完整文件是 seccomp 格式要求，不是额外扩大权限。
- 复核方法：对比 `evidence/enclio-baseline.json` 与 `jiuwenbox-lite.json` 的 `syscalls` 规则组，成品 30 组中有 25 组与基线逐字节一致；`evidence/enclio-additions.json` 的 5 组都能在成品中找到。差异即上面列出的“删 1 条 + 加 5 条”。
