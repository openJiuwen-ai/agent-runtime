# 在 OpenShift 上启用 JiuwenBox Lite 沙箱

OCP 管理员先为 Worker 安装策略、为项目授权，再由应用部署人员配置 JiuwenBox 侧车。最后新建会话，确认工具能在沙箱内执行。

本指南中的命令均从部署包的 `deploy/jiuwenswarm-ee/` 目录执行，该目录包含 `deploy.sh` 和 `ocp-lite-security/`。将 `project-a` 和 SSH 密钥路径替换为实际值。

## 1. 检查环境

在部署机确认目标集群、项目和节点范围。

```bash
oc whoami
oc whoami --show-server
oc get project project-a
oc get nodes -l node-role.kubernetes.io/worker -o wide -L kubernetes.io/arch
```

- **部署机**需要 Bash、`oc`、`jq`、`yq` v4、`sha256sum`、GNU `timeout` 和 OpenSSH。使用有权管理 SCC 和项目资源、能代服务账号检查权限的账号。
- **节点范围**包括所有带 `node-role.kubernetes.io/worker` 标签的节点。随包提供的 seccomp 配置适用于 ARM64。若包含其他架构，请先核对适用的策略，勿直接执行集群安装。
- **节点访问**使用每台 Worker 的首个 InternalIP。预先核对主机密钥并写入部署机的 `known_hosts`。默认 SSH 用户为 `core`，需要非交互式 `sudo` 权限。节点上的 SELinux 必须处于 `Enforcing` 状态。
- **共享资源**由集群内多个项目共用。更新前检查现有工作负载、持久化模板和外部 SELinux 策略依赖。若引用值发生变化，在维护窗口暂停新建会话，排空受影响的工作负载，再切换策略。

## 2. 安装并验证平台策略

按使用场景选择一行。首次部署推荐分两步执行，便于区分节点问题和项目授权问题。

| 场景 | 执行范围 |
| --- | --- |
| 首次启用 | 依次执行 2.1 和 2.2 |
| 集群策略已就绪，新增或重建项目 | 只执行 2.2，按需配置镜像凭据 |
| 同时安装集群策略并授权项目 | 使用 `./ocp-lite-security/install-lite-security.sh --ssh-key ~/.ssh/id_ed25519 project-a`，再用相同参数运行 `verify-lite-security.sh` |

### 2.1 安装 Worker 策略和集群 SCC

```bash
./ocp-lite-security/install-lite-security.sh --install-only --ssh-user core --ssh-key ~/.ssh/id_ed25519
./ocp-lite-security/verify-lite-security.sh --install-only --ssh-user core --ssh-key ~/.ssh/id_ed25519
```

安装脚本逐台检查策略摘要，内容一致时跳过写入。所有 Worker 校验通过后，脚本才会创建或更新安全上下文约束（SCC）。执行失败时脚本停止，已完成的操作不会自动撤销。排除故障后重新安装并验证。

| 交付文件 | 安装位置与作用 |
| --- | --- |
| [jiuwenbox-lite-selinux.cil](jiuwenbox-lite-selinux.cil) | Worker 上的 SELinux 模块 `jiuwenbox_lite`。专用进程域 `jiuwenbox_lite_selinux.process` 定义挂载、伪终端和网络访问等权限。 |
| [jiuwenbox-lite-seccomp.json](jiuwenbox-lite-seccomp.json) | Worker 上的 `/var/lib/kubelet/seccomp/jiuwenbox-lite-seccomp.json`。按系统调用和参数过滤侧车操作。 |
| [scc-and-rbac.yaml](scc-and-rbac.yaml) | 集群级 SCC `jiuwenbox-lite-scc` 允许选择 SELinux 上下文，接受 `runtime/default` 与 `localhost/jiuwenbox-lite-seccomp.json`。项目级对象在下一步应用。 |

### 2.2 为已有项目授权

```bash
./ocp-lite-security/install-lite-security.sh --auth-only project-a
./ocp-lite-security/verify-lite-security.sh --auth-only project-a
```

此步骤不连接 Worker。脚本创建或更新服务账号 `jiuwenbox-lite-sa`、Role 和 RoleBinding，授予以下两个账号使用专用 SCC 的权限。

- `jiuwenbox-lite-sa` 供获批的 Lite 会话 Pod 使用。
- `jiuwenswarm-agent-runtime-sa` 由应用部署流程管理，供 Agent Runtime 创建会话 Pod 使用。

可在命令末尾列出多个项目名。不指定项目时，脚本依次使用环境变量 `NAMESPACE` 和默认值 `jiuwenswarm`。环境变量 `LITE_AUTH_ONLY=1` 等同于 `--auth-only`，不要与 `--install-only` 一起使用。

### 私有镜像仓库（可选）

按凭据来源选择一条安装命令。使用仅有目标仓库读取权限的凭据，妥善保管本地配置文件。

```bash
# 复用项目中已有的 Secret
./ocp-lite-security/install-lite-security.sh --auth-only project-a --pull-secret registry-pull

# 或从部署机的 Docker 配置创建或更新 Secret
./ocp-lite-security/install-lite-security.sh --auth-only project-a --pull-secret registry-pull --docker-config /secure/config.json
```

确认拉取凭据已关联到 `jiuwenbox-lite-sa`。

```bash
./ocp-lite-security/verify-lite-security.sh --auth-only project-a --pull-secret registry-pull
```

## 3. 配置并部署应用

在部署包的 `.env.custom` 中设置以下字段。项目名应与授权目标一致。

```bash
NAMESPACE=project-a
CLUSTER_TYPE=openshift
SANDBOX_TYPE=jiuwenbox-lite
JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite_selinux.process
JIUWENBOX_LITE_SECCOMP_LOCALHOST=jiuwenbox-lite-seccomp.json
```

两个安全变量必须同时填写。SELinux 使用进程域名，seccomp 使用文件名，无需添加 `localhost/` 前缀。专用 SCC 不接受 `Unconfined`。部署脚本根据 JiuwenBox 镜像设置 `AGENT_RUNTIME_LITE_APPROVED_IMAGE`。

```bash
./deploy.sh up
```

| 部署模式 | 核对位置 |
| --- | --- |
| `full` | 核对 Manager 中保存的 JiuwenBox 容器模板与 Runtime 批准配置。逐项检查并保存不一致的字段，重新部署不能替代这一步。 |
| `routing` / `off` | 核对 StatefulSet 的 Pod 模板，确认服务账号有权使用专用 SCC，策略只配置在 JiuwenBox 侧车上。 |

JiuwenBox 容器的安全配置应包含以下字段。保留容器已有的其他安全设置。

```yaml
securityContext:
  seLinuxOptions:
    type: jiuwenbox_lite_selinux.process
  seccompProfile:
    type: Localhost
    localhostProfile: jiuwenbox-lite-seccomp.json
```

## 4. 验收真实会话

验证脚本输出 `All checks passed.` 表示所选范围的检查通过。完整检查覆盖节点策略摘要、SCC 的本地配置条目及项目账号授权。还需通过应用发起一次真实工具调用。

1. 新建会话并运行工具命令 `id`，确认返回用户和组信息，退出码为 0。
2. 找到对应的会话 Pod，将下面的 `POD` 替换为实际名称。

```bash
oc -n project-a get pods -o wide
POD=your-session-pod
oc -n project-a get pod "$POD" -o json | jq '{
  node: .spec.nodeName,
  account: .spec.serviceAccountName,
  scc: .metadata.annotations["openshift.io/scc"],
  containers: [.spec.containers[] | {name, securityContext}]
}'
```

3. 确认实际命中 `jiuwenbox-lite-scc`，并将 JiuwenBox 侧车的字段与第 3 节逐项对照。SCC 的 `RunAsAny` 允许指定 SELinux 上下文，不会自动选中 Lite 进程域。

| 现象 | 优先检查 |
| --- | --- |
| Pod 未创建 | 查看 Runtime 日志或 StatefulSet 事件，核对模板、批准值、服务账号和 SCC 准入结果。 |
| Pod 已调度，容器未启动 | 查看 Pod 事件，核对镜像凭据、目标 Worker 的 SELinux 模块和 seccomp 文件。 |
| 服务可访问，工具执行失败 | 对照请求时间和节点，检查 bwrap 错误、SELinux 审计记录及工作区挂载类型。 |

## 5. 撤销授权与卸载

先停止相关工作负载。仅停用某个项目时，只执行以下命令。脚本删除该项目的 Lite 服务账号、Role 和 RoleBinding，保留镜像凭据、共享 SCC 和节点策略。

```bash
./ocp-lite-security/rollback-lite-security.sh project-a
```

完全卸载前，逐个撤销相关项目授权，确认没有其他工作负载或策略依赖该模块。以下命令检查剩余角色绑定，随后删除共享 SCC 并逐台移除节点策略。此操作不会恢复之前的策略版本。

```bash
./ocp-lite-security/rollback-lite-security.sh --install-only --ssh-key ~/.ssh/id_ed25519
```
