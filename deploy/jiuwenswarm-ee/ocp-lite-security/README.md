# OCP Lite 平台策略安装指南

本目录提供 JiuwenSwarm Lite 沙箱在 OpenShift Container Platform（OCP）上启用专用 SELinux 类型和 Localhost seccomp 配置所需的全部平台侧材料。所有内容都在代码仓中，安装、验证和回退均由本目录脚本完成，无需在集群上手工创建资源或策略。

## 目录位置

源码中的工具位于 `deploy/jiuwenswarm-ee/ocp-lite-security/`，与 `deploy.sh` 同级。
以下命令从包含 `deploy.sh` 的目录开始执行，进入工具目录后继续完成授权、验证和回退。

## 从旧文件名升级

交付包和 SCP 使用 `jiuwenbox-lite-selinux.cil` 与 `jiuwenbox-lite-seccomp.json`。
Worker 保留模块 ID `jiuwenbox_lite`，通过同名模块替换旧策略。CIL 具体块改为
`jiuwenbox_lite_selinux`，进程域从 `jiuwenbox_lite.process` 迁移至
`jiuwenbox_lite_selinux.process`，块内 socket 类型也随之更名。更新前确认无其他策略
引用旧类型，排空所有使用旧域的工作负载。若外部模块依赖旧类型，先协调迁移。

旧版 seccomp 文件名为 `jiuwenbox-lite.json`。新 SCC 只接受新的本地文件名。
共享该 SCC 的所有项目应在同一维护窗口暂停新建会话并排空旧工作负载。
先用新版工具安装并验证节点与 SCC，再同步更新各项目的
`JIUWENBOX_LITE_SELINUX_TYPE` 和 `JIUWENBOX_LITE_SECCOMP_LOCALHOST` 并重新渲染、部署和检查新 Pod。
重新部署后，在 Manager 中逐一核对已保存的 JiuwenBox 容器模板。
对仍引用旧值的模板，编辑并保存以下两个字段，确认与 Runtime 批准值一致。

- `securityContext.seLinuxOptions.type` = `jiuwenbox_lite_selinux.process`
- `securityContext.seccompProfile.localhostProfile` = `jiuwenbox-lite-seccomp.json`（类型为 `Localhost`）

新建会话并检查实际 Pod 的侧车字段，再执行工具命令。未迁移的模板可能在 Runtime
校验时被拒，或因旧文件名无法通过 SCC。安装脚本不删除旧 JSON，确认没有引用后
由管理员清理。回退时先排空新版工作负载，用旧包恢复节点配置及 SCC，再恢复旧变量、
部署清单和已保存的模板，最后用旧版验证脚本核对并新建会话复验。

## 安装与项目恢复

部署机需有 oc、jq、yq v4、GNU timeout 和 OpenSSH。集群管理员预先核实每台 ARM64
Worker 的 InternalIP 和主机密钥并加入 known_hosts。节点用户默认 core，需有非交互
sudo 权限，节点运行 SELinux Enforcing。SSH 连接超时 10 秒，传输 60 秒，单次远程
命令 120 秒。失败时停止，已更新的节点不会自动回退，排障后重新执行并验证全部节点。

```bash
cd ocp-lite-security
# 集群级操作，首次安装或升级时执行
./install-lite-security.sh --install-only --ssh-user core --ssh-key ~/.ssh/id_ed25519
./verify-lite-security.sh --install-only --ssh-key ~/.ssh/id_ed25519

# 项目须已存在。只操作 SA 和 RBAC，不连接 Worker
./install-lite-security.sh --auth-only project-a project-b
./verify-lite-security.sh --auth-only project-a project-b

# 私有仓库二选一。使用项目内已有凭据，或从受保护的本机 Docker 配置恢复
./install-lite-security.sh --auth-only project-a --pull-secret registry-pull
./install-lite-security.sh --auth-only project-b --pull-secret registry-pull --docker-config /secure/config.json
```

只把拉取凭据关联到 jiuwenbox-lite-sa，使用专供目标项目和仓库的只读凭据，不提交配置文件。
使用已支持专用 SA 的 Runtime，并在授权后重新创建动态 Pod。项目删除后重新授权，
私有镜像还需重新提供凭据。兼容 LITE_AUTH_ONLY=1 和原有的完整安装命令
`./install-lite-security.sh project-a`。节点端分别比较已加载 CIL 与 seccomp 的 SHA-256，
相同则跳过写入。全量安装会更新共享 SCC，请先协调维护窗口。原有同名以外的历史模块
需先确认迁移方式，不自动移除。

## 应用侧配置

在部署包的 `.env.custom` 中设置：

```bash
CLUSTER_TYPE=openshift
SANDBOX_TYPE=jiuwenbox-lite
JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite_selinux.process
JIUWENBOX_LITE_SECCOMP_LOCALHOST=jiuwenbox-lite-seccomp.json
```

然后执行原有标准部署命令。两个新变量必须同时设置：只设置 seccomp 文件名会被部署脚本拒绝。SELinux 类型必须与本目录 CIL 模块定义的类型一致；seccomp 文件名必须与节点上实际安装的文件名一致。

在 OCP 上两个变量都必须设置：本目录专用 SCC 只放行 `runtime/default` 和 `localhost/jiuwenbox-lite-seccomp.json`，**不放行 `unconfined`**。若只设置 SELinux 类型而不设置 `JIUWENBOX_LITE_SECCOMP_LOCALHOST`，渲染出的 sidecar 会使用 `seccomp Unconfined`，将被该 SCC 拒绝，Pod 无法创建。代码对“只配 SELinux”的支持仅适用于没有 SCC 限制的普通 Kubernetes；OCP 部署必须同时提供经批准的 Localhost profile。

`AGENT_RUNTIME_LITE_APPROVED_IMAGE` 由部署脚本根据当前批准的 JiuwenBox 镜像自动注入，无需手工修改。

## 验证

```bash
# 在前面进入的 ocp-lite-security 目录执行
./verify-lite-security.sh project-a
```

验证内容包括：专用 SCC 是否存在、SCC 是否放行 `localhost/jiuwenbox-lite-seccomp.json`、RoleBinding 是否把 SCC 使用权限授予 Runtime 服务账号和 Lite 服务账号、每个 Worker 导出的 `jiuwenbox_lite` CIL 和节点 seccomp profile 的 SHA-256 是否分别与仓库文件一致。

集群侧验证通过后，再用真实业务链路新建会话并执行工具命令，确认会话 Pod 使用专用 SCC、sidecar 使用 `jiuwenbox_lite_selinux.process` 和 `Localhost` seccomp。

## 回退

先停止相关工作负载。默认只撤销指定项目授权，不删除仓库凭据。完全卸载前须确认没有其他项目依赖。

```bash
./rollback-lite-security.sh project-a project-b
./rollback-lite-security.sh --install-only
```

## 策略内容说明

- SELinux 模块定义一个专用抽象基础域（含 `domain`、`container_domain`、`svirt_sandbox_domain`、`mcs_constrained_type` 属性及 socket/proc/cpu_online/key 基础权限），再补充 bwrap / Enclio 实测需要的 tmpfs remount、devpts mount/open、oldroot unmount、loopback netlink 配置，以及本地代理和外向连接的端口权限。该模块以实测通过的 `suite-fixed.cil` 为准，额外允许专用域对 NFS 工作区执行 filesystem remount，block 名为 `jiuwenbox_lite_selinux`。
- seccomp profile 以该 worker 的 `RuntimeDefault` 为基线，默认动作为 `SCMP_ACT_ERRNO`（errno 38），包含 30 条规则组：显式拒绝一组危险系统调用、放行常规系统调用白名单，并精确放行 bwrap 创建 user namespace 所需的 `clone` 参数、`unshare(CLONE_NEWUSER)`、`personality`、`prctl(PR_SET_NO_NEW_PRIVS)` 和 socket 规则。该 profile 指定 `SCMP_ARCH_AARCH64` / `SCMP_ARCH_ARM`，仅适用于 ARM64 节点。
- 该 profile 与实测 worker 节点文件 SHA-256 一致；如有替换，请保持文件名 `jiuwenbox-lite-seccomp.json` 不变，或同时修改应用侧 `JIUWENBOX_LITE_SECCOMP_LOCALHOST` 与本目录脚本中的路径。若目标节点不是 ARM64，需按该架构重新导出 `RuntimeDefault` 并复核参数级规则。

### 哪些是基线自带，哪些是我们新增

两个文件都尽量复用平台已有基线，只在上面加必要权限。评审时可按下面的边界快速定位改动。

**SELinux CIL（`jiuwenbox-lite-selinux.cil`）**

- **基线/域定义部分**：`jiuwenbox_lite_base` 抽象块来自实测模块的专用域基础定义，声明 `process`、`socket` 类型，`system_r` 角色，以及 `domain`、`container_domain`、`svirt_sandbox_domain`、`mcs_constrained_type`、`file_type` 属性，并给出 socket、proc、cpu_online、container_runtime key 的基础权限。它没有继承 `container` 域，权限面比通用容器域更小。
- **新增规则**：`jiuwenbox_lite_selinux` 块内的 `typetransition` / `allow process …` 规则，是 bwrap 在 OCP 上实测需要的增量：tmpfs 下新建目录/文件选用 `container_file_t`、tmpfs remount、旧根 unmount、devpts mount/open、loopback netlink 配置、本地代理端口与出站连接权限。另有 NFS PVC 的只读绑定重挂载，未加入 device_t 放权。

**seccomp（`jiuwenbox-lite-seccomp.json`）**

- **基线部分**：文件的 26 条原始规则组来自该 ARM64 worker 的 `RuntimeDefault`（默认 `SCMP_ACT_ERRNO`，errno 38），包括危险系统调用拒绝表、常规调用放行白名单、`personality`/`socket` 参数规则、架构声明。成品的 30 条规则组里有 25 条与基线逐字节一致，这部分不是我们写的。
- **我们做的两处改动**（对照基线文件精确比对得出）：
  1. **删除 1 条**：基线里禁止 `clone` 带 namespace flags 的规则（`SCMP_CMP_MASKED_EQ`，掩码包含 `CLONE_NEWNS/NEWUTS/NEWIPC/NEWUSER/NEWPID/NEWNET/NEWCGROUP`）被移除，否则 bwrap 建 user namespace 会在 seccomp 阶段就被拒绝。
  2. **新增 5 条**：`clone` 放行两个实测参数值 `0x3c020011`（1006764049）和 `0x7c020011`（2080505873）、`unshare` 放行 `CLONE_NEWUSER`（`0x10000000`）、`chroot`/`mount`/`mount_setattr`/`pivot_root`/`umount2` 放行、`prctl` 放行 `PR_SET_NO_NEW_PRIVS`（24）。这 5 条与同事实测时整理的增量清单一一对应。
- 换句话说，seccomp 的 739 行里真正由我们改动的只有“删 1 条 + 加 5 条”，其余都是平台基线；写成完整文件是 seccomp 格式要求，不是额外扩大权限。
