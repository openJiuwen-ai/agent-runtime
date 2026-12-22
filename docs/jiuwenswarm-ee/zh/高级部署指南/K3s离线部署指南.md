# K3s 离线部署指南

本文介绍如何在已有的 K3s 集群中离线安装 **JiuwenSwarm 企业版 0.0.17g（ARM64）**，并为员工开通助手。K3s 是轻量级 Kubernetes 发行版。每个节点都通过内置的容器运行时 containerd 管理本地镜像，因此需要在所有可调度节点上备齐镜像。

先在控制节点用部署工具生成镜像清单，再到联网准备机上拉取并导出镜像。将镜像归档传入离线集群后，依次安装数据服务、运行服务和管理面。最后在企业管理台配置助手并授权，使用普通员工账号在工作台检查可用的助手。

> 本例使用双节点集群、本地账号和单副本内置数据服务。请将命名空间、存储类、域名和端口替换为实际值。如需隔离执行脚本，请在生成镜像清单前先确定第 6.1 节的沙箱配置。向量模型和内网技能库可在基础服务就绪后按需接入。

| 执行位置 | 主要操作 | 完成标志 |
| --- | --- | --- |
| 控制节点 | 检查集群，解压工具，配置站点，预览清单 | 已确认命名空间、端口、存储类，并生成完整的 `images.txt` |
| 可联网的 K3s 节点或准备机 | 按 `images.txt` 拉取 ARM64 镜像并导出 | 镜像归档和校验文件可转入离线环境 |
| 全部可调度节点 | 向缺少镜像的节点导入归档，逐节点核对 | 各节点均无缺失镜像 |
| 控制节点 | 验证跨节点读写，分批安装 | 两个节点读回的文件摘要一致，常驻服务全部就绪 |
| 管理面和用户面 | 配置模型、模板和授权，检查员工可用的助手 | 助手列表接口返回已授权的助手 |

## 1. 检查集群并准备部署工具

### 1.1 确认环境和权限

下表给出一套双节点环境的配置示例。示例节点支持 Arm SVE（Scalable Vector Extension，可伸缩向量扩展）。请根据镜像和依赖选择兼容的处理器，并结合并发任务数、执行实例规格和沙箱配置规划资源。

| 项目 | 示例配置 |
| --- | --- |
| 节点 | 1 个控制节点、1 个工作节点，均可调度业务负载 |
| 单节点资源 | ARM64，8 核 CPU，约 15.6 GiB 内存 |
| 操作系统 | Ubuntu 22.04.5 LTS |
| 集群 | K3s `v1.37.1+k3s1`，containerd `2.3.4-k3s1` |
| 持久存储 | 已有存储类 `nfs-jiuwenswarm-ee`，通过网络文件系统（NFS）动态分配卷，支持多节点读写（ReadWriteMany，简称 RWX） |
| 数据服务 | 由部署工具在集群内安装 MariaDB、Redis 和 MinIO |
| 模型服务 | 从执行实例所在网络可访问的内网对话模型 API |

安装前请按以下清单确认环境。

- **检查存储能力**。本例的数据卷使用单节点读写（ReadWriteOnce，简称 RWO），网关和工作区使用多节点读写（RWX）。本例四个 PVC（持久卷声明）合计申请 16 GiB，跨节点测试另需 1 GiB 临时卷。使用 NFS 时，确认每个可调度节点都能访问 NFS 服务并已安装挂载工具，例如 Ubuntu 的 `nfs-common`。
- **核对部署权限**。安装账号需要读取节点、全局 Service 和存储类，创建命名空间，并管理业务资源、服务账号、角色和绑定。请集群管理员审核并授权清单中的 `Role`、`RoleBinding`、`ClusterRole` 和 `ClusterRoleBinding`。即使关闭管理面直接部署功能，管理面清单中仍包含对 `nodes` 和 `nodes/proxy` 的 `get` 权限。
- **核对测试权限**。第 3.3 节需要在临时命名空间创建、查看 Pod 和 PVC，执行 `kubectl exec`，测试结束后还需清理临时资源。权限受限时请集群管理员协助。
- **准备命令行工具**。控制节点需要 Bash 4.3 或更高版本、与集群兼容的 `kubectl`、Mike Farah 发布的 `yq` v4 以及下方命令列出的工具。联网准备机需要 Bash、`sha256sum` 和可用的 K3s containerd。使用独立准备机时，选择与目标环境相同的架构和 K3s 版本。

下列检查在控制节点执行。请确认 `kubectl config current-context` 输出的集群上下文正确。

```bash
(
  set -e
  printf 'Bash %s\n' "$BASH_VERSION"
  for cmd in bash kubectl yq jq openssl python3 unzip sha256sum k3s ss; do
    command -v "$cmd" >/dev/null || { printf '缺少工具 %s\n' "$cmd" >&2; exit 1; }
  done
  yq --version
  kubectl config current-context
  kubectl get nodes -L kubernetes.io/arch,kubernetes.io/hostname
  kubectl get namespaces
  kubectl get storageclass
  kubectl get svc -A
  ss -lntu
)
```

确认两个节点的状态均为 `Ready`，架构均为 `arm64`，记录各自的 `kubernetes.io/hostname` 标签值。分别在两个节点上执行 `sudo k3s ctr version` 和 `ss -lntu`，检查容器运行时和本机监听端口。下文使用节点端口（NodePort）`30410` 和 `30411`，请确认这两个端口在集群允许范围内，尚未分配给其他服务。

### 1.2 获取并校验工具包

从 JiuwenSwarm 企业版 0.0.17g 的发行制品或交付介质中取得 ARM64 部署工具包 `JiuwenSwarm_DeployTool_OCP_0.0.17g_arm64.zip`，将其复制到控制节点的独立目录。**工具包只提供部署脚本、配置和模板，业务镜像需另行准备。** 按第 2 节生成镜像清单后，再按第 3 节准备镜像。

在控制节点进入 ZIP 所在目录，校验并解压。以下 SHA-256 适用于上述 0.0.17g ARM64 工具包（134,727 字节）。校验失败时，请停止解压并核对下载来源和版本。

```bash
umask 077
MEDIA_DIR="$PWD"
ZIP=JiuwenSwarm_DeployTool_OCP_0.0.17g_arm64.zip
printf '%s  %s\n' '30b4695e8ab93788ec56f49ba0765dee742f3b28edc2767ae8eab6342abe2164' "$ZIP" |
  sha256sum -c - &&
RUN_DIR=$(mktemp -d "$HOME/jiuwenswarm-ee.XXXXXXXX") &&
unzip -q "$ZIP" -d "$RUN_DIR" &&
cd "$RUN_DIR/${ZIP%.zip}" &&
test -x ./deploy.sh && test -s .env.custom &&
printf '安装目录 %s\n介质目录 %s\n' "$PWD" "$MEDIA_DIR"
```

看到 `OK` 和两个目录的路径后再继续。记录路径，在同一终端完成控制节点上的操作。下文的**安装目录**指 `deploy.sh` 所在目录，**介质目录**（`MEDIA_DIR`）用于存放 ZIP、镜像清单和归档。

## 2. 配置站点并预览清单

### 2.1 设置站点参数

在安装目录中复制随包配置，保留原有镜像名、标签和副本数。

```bash
test -s .env.custom && test ! -e site.env &&
cp .env.custom site.env && chmod 600 site.env &&
printf '已创建 site.env\n'
```

编辑 `site.env`，在原行修改已有配置，补充缺少的配置。每个键单独占一行，从行首写起，不要在值后追加注释。请直接填写实际值，部署工具不会展开 `${NAMESPACE}` 等变量。新装时选择未占用的命名空间和独立的 Redis 键前缀，按实际环境设置存储类、端口和证书域名。

```dotenv
NAMESPACE=jiuwenswarm-ee
CLUSTER_TYPE=k8s
MODE=product
MOUNT_TYPE=sc
DATA_STORAGE_CLASS=nfs-jiuwenswarm-ee
WORKSPACE_STORAGE_CLASS=nfs-jiuwenswarm-ee
DB_TYPE=mariadb
DB_HOST=
REDIS_HOST=
REDIS_KEY_PREFIX=jiuwenswarm-ee:
OBS_URL=
OBS_BUCKET=jiuwenswarm
WEB_NODE_PORT=30410
MANAGER_WEB_NODE_PORT=30411
WEB_TLS_VERIFY=true
WEB_TLS_HOSTS=swarm.example.com
AGENT_RUNTIME_DEPLOY_MODE=full
SANDBOX_TYPE=off
MANAGER_RUNTIME_DEFAULTS_ENABLED=true
MANAGER_DEPLOY_ENABLED=false
```

| 配置 | 本例的行为 |
| --- | --- |
| `MODE=product`、`MOUNT_TYPE=sc` | 使用镜像内的程序，按存储类申请数据卷和共享工作区卷 |
| `DB_HOST=`、`REDIS_HOST=`、`OBS_URL=` | 使用集群内的 MariaDB、Redis 和 MinIO。等号后不填值，不加注释。使用外部数据库或对象存储时，第一批预览和安装命令也要移除相应组件，不能照搬下面的 `up mariadb minio` |
| `REDIS_KEY_PREFIX`、`OBS_BUCKET` | 分别指定 Redis 键前缀和对象存储桶名。更改命名空间时一并核对，前缀应填写实际值 |
| `WEB_TLS_HOSTS` | 填写员工访问时使用的域名或节点 IP。多个地址用英文逗号分隔，省略协议和端口 |
| `AGENT_RUNTIME_DEPLOY_MODE=full` | Agent Runtime（运行时服务）按需创建、复用和回收 AgentServer（处理员工任务的执行实例） |
| `SANDBOX_TYPE=off` | 基础配置不启用 JiuwenBox 代码沙箱，仅供受控的文本测试。需要隔离执行脚本时，先完成第 6.1 节 |
| `MANAGER_RUNTIME_DEFAULTS_ENABLED=true` | 生成管理面可导入的默认运行时配置。部署后仍需检查助手实际绑定的模板 |
| `MANAGER_DEPLOY_ENABLED=false` | 关闭从管理面直接发起部署的功能。管理面本身仍需在第 4 节安装 |

### 2.2 设置服务口令

在 `site.env` 中补齐以下四项。每项单独执行一次 `openssl rand -hex 16`，用生成的随机值替换尖括号和其中的说明。不要使用空值或沿用占位符。

```dotenv
MARIADB_ROOT_PASSWORD="<MariaDB 管理员口令>"
REDIS_PASSWORD="<Redis 口令>"
MINIO_ROOT_PASSWORD="<MinIO 管理员口令>"
WEB_SERVER_DB_PASSWORD="<用户面后端读取管理库的口令>"
```

`WEB_SERVER_DB_PASSWORD` 供用户面后端读取管理库视图，与员工登录口令相互独立。预览通过后仍需检查四项口令。MariaDB 管理员口令仅在数据库首次初始化时生效。若复用已有数据卷，修改配置文件不会同步修改库内账号。

> `site.env` 和生成目录 `conf/` 含有凭据。仅允许安装人员访问，向联网准备机传递镜像清单时只复制 `images.txt`。

### 2.3 按安装顺序预览

在控制节点的安装目录中，依次预览数据服务、运行服务和管理面的部署清单。`--render-only` 只生成配置文件，不向集群提交资源。预览过程中工具可能查询集群中的 Service 和 DNS 配置，请先确认 `kubectl` 指向目标集群。

```bash
export DEPLOY_ENV_FILE="$PWD/site.env"
kubectl config current-context &&
./deploy.sh up mariadb minio --render-only &&
./deploy.sh up --render-only &&
./deploy.sh manager up --render-only &&
test -s conf/agentserver.json && test -s conf/manager-runtime-defaults.yaml &&
WS_NS=$(yq -Ner 'select(.kind == "Deployment") | .metadata.namespace' conf/identity.yaml) &&
printf '业务命名空间 %s\n' "$WS_NS" &&
yq -Nr 'select(.kind == "Service" and .spec.type == "NodePort") |
  .metadata.name as $svc | .spec.ports[] | [$svc, .name, .nodePort, .port] | @tsv' conf/*.yaml &&
yq -Nr 'select(.kind == "PersistentVolumeClaim") |
  [.metadata.name, .spec.storageClassName, .spec.accessModes[0], .spec.resources.requests.storage] | @tsv' conf/*.yaml &&
yq -Nr 'select(.kind == "ConfigMap" and .metadata.name == "jiuwenswarm-gateway-envfile") |
  ["Redis", .data.REDIS_HOST, .data.REDIS_PORT] | @tsv' conf/*.yaml
```

第二批生成执行实例模板 `conf/agentserver.json`，第三批据此生成管理面默认模板。请保留以上顺序。核对输出中的命名空间、入口、工作区卷和 Redis 地址。以下为本例在未发现端口占用时的预览结果，数据服务的端口可能与实际集群不同。

```text
业务命名空间 jiuwenswarm-ee
jiuwenswarm-manager-web-nodeport  http   30411  5273
mariadb-nodeport                  mysql  30000  3306
minio-api-nodeport                api    30001  9000
minio-console-nodeport            console 30002  9001
jiuwenswarm-web-nodeport          https  30410  5173
gateway-pvc      nfs-jiuwenswarm-ee  ReadWriteMany  1Gi
mariadb-pvc      nfs-jiuwenswarm-ee  ReadWriteOnce  4Gi
minio-pvc        nfs-jiuwenswarm-ee  ReadWriteOnce  10Gi
jiuwenswarm-pvc  nfs-jiuwenswarm-ee  ReadWriteMany  1Gi
Redis  jiuwenswarm-redis.jiuwenswarm-ee  6379
```

请核对四张卷声明的名称、存储类、访问模式和申请容量。MariaDB 和 MinIO 的三个节点端口由工具分配，实际值以安装结果为准。预览不预留端口。需要固定时，可在 `site.env` 中设置 `MARIADB_NODE_PORT`、`MINIO_API_NODE_PORT` 和 `MINIO_CONSOLE_NODE_PORT`，五个节点端口应互不重复。

`WS_NS` 保存本次安装的命名空间。若命名空间意外变成 `default`，先按第 7.1 节检查配置。预览中的 `mariadb-headless.default` 和 `minio-headless.default:9000` 是临时地址，正式安装时工具会查找实际实例。需要调整配置时修改 `site.env` 并重新预览，安装时工具会重新生成清单。

### 2.4 生成完整的镜像清单

**请同时检查常驻服务和按需创建的执行实例。** 本例的 YAML 清单引用了 10 个镜像。第 11 个镜像属于 AgentServer，仅出现在 `conf/agentserver.json` 中。漏掉它时，常驻服务仍可能全部就绪，员工首次发起对话时才会遇到镜像拉取失败。

```bash
(
  set -euo pipefail
  export LC_ALL=C
  test -s conf/agentserver.json
  {
    yq -N -o=json -I=0 '.' conf/*.yaml &&
    cat conf/agentserver.json
  } | jq -r '.. | objects | .image? | strings' | sort -u > "$MEDIA_DIR/images.txt"
  test -s "$MEDIA_DIR/images.txt"
  printf '清单中的镜像数 %s\n' "$(wc -l < "$MEDIA_DIR/images.txt")"
  cat "$MEDIA_DIR/images.txt"
)
```

本例应得到 11 个不同的镜像引用，包括 MariaDB、MinIO、Redis、网关、运行时、执行实例、身份中心，以及管理面和用户面各自的前端和后端。逐项检查仓库、名称和标签。启用沙箱或更改服务组合后，以重新生成的清单为准。

## 3. 导入镜像并验证共享存储

### 3.1 在联网节点导出镜像

在能访问镜像仓库、可执行 `sudo k3s ctr version` 的 ARM64 K3s 节点上拉取并导出镜像。若集群内所有节点均离线，请使用符合上述条件的独立联网准备机。

将控制节点介质目录中的 `images.txt` 复制到联网节点的空目录。逐项核对镜像来源后，在该目录中执行以下命令。导出时要保留完整仓库名和标签。此处 `k8s.io` 是 containerd 存放 Kubernetes 镜像的命名空间，与业务命名空间 `WS_NS` 无关。

```bash
(
  set -euo pipefail
  test -s images.txt
  mapfile -t images < images.txt
  for image in "${images[@]}"; do
    sudo k3s ctr -n k8s.io images pull --platform linux/arm64 "$image"
  done
  sudo k3s ctr -n k8s.io images export --platform linux/arm64 images-arm64.tar "${images[@]}"
  sha256sum images.txt images-arm64.tar > images-arm64.sha256
)
```

将 `images-arm64.tar` 和 `images-arm64.sha256` 传到控制节点的介质目录，保留原始 `images.txt`。其他需要导入的节点各准备一个目录，将归档、校验文件和 `images.txt` 一起放入。对已拉取全部镜像的工作节点，保留导出时的三个文件即可。

第 3.3 节需要一个含 `sh`、`sleep` 和 `sha256sum` 的 ARM64 测试镜像，运行用户需能在挂载的 `/probe` 目录中写入文件。可使用两个节点上已有的同名镜像，也可提前将测试镜像分别导入两个节点。该镜像不计入 11 个业务镜像。

### 3.2 在每个节点导入并核对

在每个可调度节点上分别校验文件并核对镜像。控制节点沿用第 1.2 节的 `MEDIA_DIR`。在工作节点上先进入存放上述三个文件的目录，执行 `MEDIA_DIR="$PWD"`。已拉取全部镜像的节点可跳过下方的 `images import` 命令，仍需核对镜像清单。

```bash
(
  set -euo pipefail
  cd "$MEDIA_DIR"
  export LC_ALL=C
  sha256sum -c images-arm64.sha256
  sudo k3s ctr -n k8s.io images import images-arm64.tar
  sudo k3s ctr -n k8s.io images list -q | sort -u > images-on-this-node.txt
  missing=$(comm -23 images.txt images-on-this-node.txt)
  if [[ -n "$missing" ]]; then
    printf '本节点缺少以下镜像\n%s\n' "$missing" >&2
    exit 1
  fi
  printf '本节点已备齐清单中的镜像。\n'
)
```

`OK` 表示文件校验通过。请确认每个节点都显示“本节点已备齐清单中的镜像”。若有缺失，按输出中的完整名称和标签补齐。清单比较只检查名称和标签。复用已有节点时，还应与制品来源核对镜像摘要，避免加载同一标签下的旧镜像或定制镜像。本例使用 `IfNotPresent` 拉取策略，节点本地缺少镜像时会尝试访问镜像仓库。

### 3.3 在控制节点验证跨节点读写

PVC 显示 `Bound` 表示卷已分配。为检查网关和工作区的共享存储，请在不同节点上分别启动一个 Pod（容器组），挂载同一个测试卷。在一个节点写入文件，在另一个节点读回并比较 SHA-256 摘要。

在安装目录执行以下命令，按提示输入两个节点的 `kubernetes.io/hostname` 标签值及测试镜像全名。命令会新建一个临时命名空间、一个 1 GiB 的测试卷和两个测试 Pod，使用与工作区相同的存储类。测试 Pod 只使用节点上已导入的镜像。

```bash
(
  set -euo pipefail
  kubectl get nodes -L kubernetes.io/hostname
  sc=$(yq -Ner 'select(.kind == "PersistentVolumeClaim") | .spec.storageClassName' conf/swarm-pvc.yaml)
  printf '测试工作区存储类 %s\n' "$sc"
  read -r -p '写入节点的 hostname 标签 ' writer
  read -r -p '读取节点的 hostname 标签 ' reader
  read -r -p '已导入的测试镜像全名 ' img
  [[ -n "$writer" && -n "$reader" && "$writer" != "$reader" && -n "$img" ]] || {
    printf '请提供两个不同的节点标签和完整镜像名。\n' >&2
    exit 1
  }
  probe_ns="jiuwenswarm-rwx-$(date +%s)"
  kubectl create namespace "$probe_ns"
  printf '本次测试命名空间 %s\n' "$probe_ns"
  kubectl -n "$probe_ns" create -f - <<PVC
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: shared
spec:
  storageClassName: "$sc"
  accessModes: [ReadWriteMany]
  resources:
    requests:
      storage: 1Gi
PVC
  for role in writer reader; do
    node="$writer"
    if [ "$role" = reader ]; then node="$reader"; fi
    jq -n --arg role "$role" --arg node "$node" --arg img "$img" '{
      apiVersion:"v1", kind:"Pod", metadata:{name:$role}, spec:{
        restartPolicy:"Never", nodeSelector:{"kubernetes.io/hostname":$node},
        volumes:[{name:"data",persistentVolumeClaim:{claimName:"shared"}}],
        containers:[{name:"probe",image:$img,imagePullPolicy:"Never",
          command:["sh","-c","sleep 900"],volumeMounts:[{name:"data",mountPath:"/probe"}]}]}}' |
      kubectl -n "$probe_ns" create -f -
  done
  kubectl -n "$probe_ns" wait --for=condition=Ready pod/writer pod/reader --timeout=180s
  kubectl -n "$probe_ns" get pods -o wide
  kubectl -n "$probe_ns" exec writer -- sh -c 'printf "%s\n" "$1" > /probe/site-check' sh "$probe_ns"
  sum_a=$(kubectl -n "$probe_ns" exec writer -- sha256sum /probe/site-check)
  sum_b=$(kubectl -n "$probe_ns" exec reader -- sha256sum /probe/site-check)
  if [[ -z "$sum_a" || "$sum_a" != "$sum_b" ]]; then
    printf '两节点读回的文件摘要不一致。\n' >&2
    exit 1
  fi
  printf '两节点摘要一致 %s\n' "$sum_b"
)
```

检查 `writer` 和 `reader` 的 `NODE` 列，确认分布在两个节点上，末行显示“两节点摘要一致”。这项测试只确认测试 Pod 能跨节点读写。业务容器仍需以实际运行用户检查工作区目录权限。若测试失败，保留命名空间名称，按第 7.1 节检查卷和 Pod 事件。

测试结束后，用 `kubectl -n <临时命名空间> get pod,pvc` 核对脚本输出的临时命名空间和其中的资源。确认只包含本次测试内容后，执行 `kubectl delete namespace <本次测试命名空间>` 清理。不要删除业务命名空间。若存储类保留后端卷，请按集群的回收策略处理测试数据。

## 4. 分批安装并检查状态

### 4.1 安装数据服务、运行服务和管理面

回到控制节点的安装目录。先限制入口访问范围，初始口令修改前只允许安装人员访问管理面和用户面。部署工具还会为 MariaDB、MinIO API 和 MinIO 控制台分配节点端口。第一批安装前，请通过防火墙或安全组限制这些端口的访问来源。例如，按第 2.3 节固定端口后，可仅允许运维网段访问 MinIO 控制台（示例端口 `30002`），禁止员工网段直连数据库（示例端口 `30000`）。安装后按第 4.2 节核对实际端口。

部署工具会在每一批安装时重新读取 `site.env`。如果预览后修改过配置，请重新执行第 2.3～2.4 节，按第 3 节补齐新增镜像。

在安装目录执行以下命令，确认当前集群正确，预览清单中的业务命名空间与 `site.env` 中的 `NAMESPACE` 一致。如更换过终端，请同时将 `MEDIA_DIR` 设为第 1.2 节记录的介质目录。

```bash
export DEPLOY_ENV_FILE="$PWD/site.env"
test -s "$DEPLOY_ENV_FILE" &&
kubectl config current-context &&
WS_NS=$(yq -Ner 'select(.kind == "Deployment") | .metadata.namespace' conf/identity.yaml) &&
printf '业务命名空间 %s\n' "$WS_NS"
```

按表中顺序逐批执行。**每执行一批，先完成第 4.2 节的检查，再开始下一批。**

| 顺序 | 安装命令 | 本批应就绪的工作负载 |
| --- | --- | --- |
| 1. 数据服务 | `./deploy.sh up mariadb minio` | `mariadb`、`minio` 及各自的数据卷 |
| 2. 运行服务 | `./deploy.sh up` | `jiuwenswarm-redis`、`jiuwenswarm-agent-runtime`、`jiuwenswarm-gateway` |
| 3. 身份中心、管理面和用户面 | `./deploy.sh manager up` | `jiuwenswarm-identity`、`jiuwenswarm-manager-server`、`jiuwenswarm-manager-web`、`jiuwenswarm-web-server`、`jiuwenswarm-web` |

第一批完成后，确认 MariaDB 和 MinIO 的 StatefulSet（有状态工作负载）及其数据卷都在目标命名空间。后续安装会先在目标命名空间查找这两个实例，未找到时可能复用 `default` 中的实例。若结果与预期不符，先检查命名空间和访问权限。

### 4.2 核对工作负载、卷和服务

```bash
kubectl -n "$WS_NS" get deploy,sts,pod -o wide
kubectl -n "$WS_NS" get pvc,svc
kubectl -n "$WS_NS" get events --sort-by=.lastTimestamp
```

本例各常驻工作负载的 `READY` 列应为 `1/1`，已使用的 PVC 应为 `Bound`。检查实际节点端口并处理仍在重复出现的异常事件。

第三批结束后，单独等待用户面后端就绪。0.0.17g 的部署脚本可能在该服务就绪前返回。

```bash
kubectl -n "$WS_NS" rollout status deployment/jiuwenswarm-web-server --timeout=300s
```

命令输出 `successfully rolled out` 且 10 个常驻工作负载均就绪后，继续配置助手。使用 `full` 模式时，AgentServer 按需创建，尚未收到任务时可以没有执行实例。

## 5. 配置助手与员工权限

### 5.1 确认入口和登录账号

执行 `kubectl -n "$WS_NS" get svc` 核对节点端口。下表中的域名和地址需替换为实际值。

| 入口 | 访问地址示例 | 集群内服务 |
| --- | --- | --- |
| 管理面（企业管理台） | `http://<节点IP>:30411` | `jiuwenswarm-manager-web:5273` |
| 用户面（员工工作台） | `https://swarm.example.com:30410/auth` | `jiuwenswarm-web:5173` |

`WEB_TLS_VERIFY=true` 为用户面启用 HTTPS。使用工具签发的证书时，核对 `conf/web-ca.crt` 的来源并按组织的证书管理流程配置信任。访问域名需与证书匹配，反向代理需支持 WebSocket。管理面的 HTTP 入口不加密传输内容，仅限在受控内网使用。跨网络访问时应通过 HTTPS 代理接入。

**通过本机端口转发首次登录管理面（可选）**

在已配置 `kubectl` 且有端口转发权限的管理终端上执行以下命令，将本机端口 `15273` 转发到管理面服务的 `5273` 端口。请将 `jiuwenswarm-ee` 替换为实际业务命名空间。

```bash
kubectl -n jiuwenswarm-ee port-forward --address 127.0.0.1 service/jiuwenswarm-manager-web 15273:5273
```

看到 `Forwarding from 127.0.0.1:15273` 后，保持命令运行，在同一台电脑的浏览器中打开 `http://127.0.0.1:15273`。端口转发不会关闭管理面的节点端口，仍需按第 4.1 节限制访问。

**首次登录并修改口令**

使用管理员账号 `admin` 和交付的初始口令进入管理面，立即修改口令并停用闲置示例账号。如使用了端口转发，完成后回到终端按 `Ctrl+C` 停止转发。

0.0.17g 的初始账号配置位于工具包的 `templates/identity.template.yaml`。在 `site.env` 中设置 `IDENTITY_ADMIN_PASSWORD` 或 `IDENTITY_USER1_PASSWORD` 不会改写本版本模板中的初始口令。复用已有身份库时，请使用库中已设置的账号和口令。

### 5.2 配置助手模板并授权

**Agent 模板**定义助手使用的模型和工具，**运行时模板**定义执行镜像和资源规格。两份模板配对后，员工还需同时获得集群准入、运行资源和 Agent 资源三项权限，才能在工作台使用该助手。请按下表在管理面配置。

| 顺序 | 管理面位置 | 操作 |
| --- | --- | --- |
| 1 | 身份中心 → 用户 | 创建或选择一个普通员工账号，用于检查助手访问权限 |
| 2 | Agent 资源 → 模型 | 登记内网对话模型的服务地址、模型标识和密钥。确认执行实例所在网络能访问该服务 |
| 3 | Agent 资源 → Agent 模板 | 新建助手模板，填写助手名称，选择上一步登记的模型作为默认模型并保存 |
| 4 | 运行时资源 → 运行时模板 | 选择本次部署生成的默认模板。若列表中没有该模板，单击「导入」，选择安装目录中的 `conf/agentserver.json`。核对命名空间、AgentServer 镜像和沙箱设置 |
| 5 | 其他 → Agent ID | 核对 Agent 模板和运行时模板的组合。若界面要求手动登记且尚未配对，请登记该组合并确认助手标识（`agent_id`） |
| 6 | 集群管理 | 首次接入时选择「连接已有服务」，填写集群名称和业务命名空间，核对网关和运行时地址，单击「保存并检查连接」。若集群已接入，直接核对现有配置 |
| 7 | 配置工作台 → 集群准入 | 将员工添加到目标集群的准入列表 |
| 8 | 配置工作台 → Agent 资源、运行资源 | 分别为员工授权第 3 步的 Agent 模板和第 4 步的运行时模板，保存配置 |

按组织授权时，请确认员工已加入目标组织，并为该组织配置集群准入、运行资源和 Agent 资源三项权限。

管理面和业务服务在同一集群时，可按服务名与命名空间核对以下两个内部地址。若修改了 `NAMESPACE`，请同步替换地址中的 `jiuwenswarm-ee`。

- 网关 `http://jiuwenswarm-gateway.jiuwenswarm-ee:19000`
- 运行时 `http://jiuwenswarm-agent-runtime.jiuwenswarm-ee:8091`

### 5.3 检查助手列表接口

1. 在浏览器中打开员工工作台，使用已授权的普通员工账号登录。若浏览器提示证书错误，请先核对访问域名和证书信任链。
2. 打开浏览器开发者工具的「网络」面板，筛选 `agent-contexts`，刷新工作台并查看助手列表请求的响应。后端接口为 `GET /api/v1/user-console/agent-contexts`，通过网关访问时请求路径的前缀可能不同。
3. 确认 HTTP 状态码为 `200`，`contexts` 数组包含目标助手。若列表为空，请根据 `empty_reason` 的值按第 7.2 节排查。

账号仅获授权访问一个助手时，`contexts` 应包含一条记录，`empty_reason` 应为 `null`。工作台会直接进入该助手的会话页面。

## 6. 按需配置扩展服务

根据业务需要选择扩展服务。部署工具可生成沙箱和技能库的接入配置。沙箱镜像、向量模型服务、技能库服务和技能安装包需另行准备。

| 需求 | 扩展服务 | 检查项 |
| --- | --- | --- |
| 隔离执行脚本 | JiuwenBox 代码沙箱 | 执行实例中包含已就绪的沙箱容器 |
| 将文本转换为向量 | 向量模型服务 | 接口返回的向量数量与输入文本数量一致，维度符合模型规格 |
| 从内网获取技能 | SkillHub 技能库 | 可以查询技能目录，安装接口返回成功 |

### 6.1 使用 JiuwenBox 隔离执行脚本

JiuwenBox 是与 AgentServer 同处一个 Pod 的独立容器。0.0.17g 的动态模板使用 root 启动该容器，增加 `SYS_ADMIN` 和 `NET_ADMIN` 权限，将 seccomp 和 AppArmor 配置为 `Unconfined`，并挂载宿主机的 `/sys/fs/cgroup`。容器启动身份和沙箱内执行脚本的身份应分别核对。先由集群管理员审核准入要求，在隔离的测试环境验证。

1. 在 `site.env` 中将 `SANDBOX_TYPE` 改为 `jiuwenbox`，确认 `JIUWENBOX_IMAGE` 指向预期的 ARM64 镜像。
2. 按第 2.3～2.4 节重新预览并生成完整镜像清单。确认 `conf/agentserver.json` 中出现 `c-jiuwenbox`。本例仅改变沙箱开关时，镜像数从 11 增至 12。按第 3 节分发新归档，并核对每个可调度节点。
3. 在控制节点的安装目录确认已设置 `DEPLOY_ENV_FILE` 并评估更新对现有会话的影响，依次执行 `./deploy.sh up runtime` 和 `./deploy.sh manager up`。在管理面核对本次生成的运行时模板、助手的模板组合及实际生效的授权规则，确认配置已同步。
4. 在应用新模板后，选择新创建的执行实例。使用 `kubectl -n "$WS_NS" get pods -o wide` 查看状态，使用 `kubectl -n "$WS_NS" describe pod <执行Pod名>` 核对容器名称和镜像。仅包含 AgentServer 和 JiuwenBox 两个容器时，`READY` 应为 `2/2`。

5. 通过 `sandbox_run_command` 在新沙箱中执行一条脚本命令。以预装了 `requests` 的镜像为例，执行 `python3 -c "import requests; print(requests.__version__)"`。确认工具返回 `exit_code=0`，且输出的版本号与镜像中的依赖版本一致。如遇报错，按第 7.3 节排查。

若新实例只有一个容器，请检查助手绑定的运行时模板是否已更新并同步。模板匹配规则见第 7.2 节。需要额外的 Python 依赖时，请将依赖预装到沙箱镜像，使用独立的镜像标签，并将镜像分发到所有可调度节点。

### 6.2 配置向量模型服务

向量模型将文本转换为数值向量，供检索工具计算文本相似度。请准备内网可访问的向量模型服务，并确认模型名称、接口地址和鉴权方式。

1. 从检索组件所在网络检查向量服务是否可用。对于兼容 OpenAI 向量接口的服务，向 `POST /v1/embeddings` 提交以下请求体。将 `model` 替换为实际模型标识，并按服务要求设置鉴权信息。

   ```json
   {
     "model": "BAAI/bge-small-zh-v1.5",
     "input": ["如何创建工作区", "如何配置助手"]
   }
   ```

2. 确认接口返回 HTTP `200`，`data` 数组的长度与输入文本数量一致，每项的 `embedding` 维度符合模型规格。例如，使用 Text Embeddings Inference（TEI，向量推理服务）加载 `BAAI/bge-small-zh-v1.5` 时，上述两段输入应返回两条向量，每条包含 512 个数值。

3. 在管理面进入「Agent 资源 → 向量模型」，新建向量模型，填写服务地址、模型标识和鉴权信息，保存并确认模型已启用。
4. 在「Agent 资源 → Agent 模板」中编辑目标助手模板，在「可选能力配置」的「向量模型」中选择已启用的模型并保存。确认目标集群的 Agent 资源引用了该助手模板。

### 6.3 接入内网技能库

内网技能库（SkillHub）提供技能目录和安装包。请先准备符合当前版本接口要求的技能库服务和一个可供安装的技能。目录服务和下载服务可以使用不同的主机，执行实例所在网络需能访问这两个地址。

在 `site.env` 中配置目录服务地址和允许下载的主机。请替换以下示例域名，下载白名单只填写主机名。

```dotenv
TEAM_SKILLS_HUB_BASE_URL=https://skills.example.com
TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS=files.example.com
```

重新预览清单，核对 `conf/agentserver-env.configmap.yaml` 中的上述两项。按第 4 节更新运行服务和管理面，确认新建的执行实例已加载配置。

使用具有技能安装权限的账号，依次调用 AgentServer 的以下接口。将 `<关键词>` 替换为已有技能的名称。安装前请核对技能来源和版本。

| 操作 | 请求 | 检查项 |
| --- | --- | --- |
| 搜索技能 | `GET /api/v1/skills/teamskillshub/search?q=<关键词>` | 确认结果中包含目标技能，记录其 `asset_id` 和 `name` |
| 安装技能 | `POST /api/v1/skills/teamskillshub/install` | 在请求体中传入上一步的 `asset_id` 和 `name`。确认响应中 `success` 为 `true`，`source` 为 `teamskillshub` |
| 查询已安装技能 | `GET /api/v1/skills/installed?source=teamskillshub` | 确认 `plugins` 包含目标技能，且该技能的 `marketplace` 为 `teamskillshub` |

安装接口返回 HTTP `200` 时，仍需检查 `success` 字段。若能搜索到技能但安装失败，请按第 7.3 节排查。

## 7. 常见问题

### 7.1 安装和启动

**修改了 `site.env`，为什么业务命名空间仍是 `default`？**

在安装目录执行 `printf '%s\n' "$DEPLOY_ENV_FILE"`。若变量未设置，工具会读取随包的 `.env.custom`。执行 `export DEPLOY_ENV_FILE="$PWD/site.env"` 后重新预览，核对命名空间、服务类型和两个入口端口。若已在其他命名空间创建资源，先核对其归属和数据，再决定如何处理。

**新建了命名空间，为什么仍然提示端口冲突？**

NodePort 在整个集群内分配。执行 `kubectl get svc -A` 检查其他命名空间，执行 `ss -lntu` 检查安装机的监听端口，再确认 `WEB_NODE_PORT` 和 `MANAGER_WEB_NODE_PORT` 没有重复。更换端口后重新预览并更新访问地址。

**预览通过，安装时却提示存储类不存在，或者 PVC 一直处于 `Pending`。**

预览通过仅表示清单已生成。0.0.17g 的安装脚本在没有读取权限和存储类确实不存在时都可能提示“存储类不存在”。请使用安装账号执行 `kubectl get storageclass <存储类名>`。

- 返回 `NotFound`（HTTP 404）时，核对 `DATA_STORAGE_CLASS`、`WORKSPACE_STORAGE_CLASS` 与集群中的名称。
- 返回 `Forbidden`（HTTP 403）时，执行 `kubectl auth can-i get storageclasses.storage.k8s.io/<存储类名>` 检查读取权限。
- 存储类存在时，执行 `kubectl -n "$WS_NS" describe pvc <卷声明名>` 查看供卷事件。若采用 `WaitForFirstConsumer`，卷可能要等到使用它的 Pod 参与调度后才会绑定，需同时检查 Pod 事件。第 3.3 节的测试卷位于临时命名空间，卷声明名为 `shared`。

**部署命令已结束，用户面后端为什么仍为 `0/1`？**

`jiuwenswarm-web-server` 的 `/health` 检查存活状态，服务能否接收请求以就绪检查 `/ready` 为准。若第 4.2 节的等待命令超时，查看 Pod 事件并执行 `kubectl -n "$WS_NS" logs deployment/jiuwenswarm-web-server --tail=80`。连接身份服务失败时检查 `jiuwenswarm-identity` 的状态。提示管理库视图缺失或无权访问时，检查管理服务初始化日志和用户面后端的数据库账号。

### 7.2 员工登录与助手访问

**员工登录后看不到已配置的助手。**

按第 5.3 节查看助手列表接口的响应。若返回空列表，请检查 `empty_reason` 字段。

| 现象 | 重点检查 |
| --- | --- |
| `no_grant` | 检查员工或所属组织是否具备集群准入、Agent 资源和运行资源权限，并核对授权有效期及拒绝规则 |
| `no_agent_template` | 按该版本的模板匹配逻辑，核对实际匹配的 Agent 模板和运行时模板是否已在「其他 → Agent ID」中配对登记 |
| 能看到其他助手，缺少目标助手 | 核对目标助手的授权和运行资源优先级。0.0.17g 按优先级数值从小到大选取首条匹配规则，再查找模板组合。若匹配了其他运行时模板，请调整规则优先级或模板组合 |

**助手可见，创建会话却返回 HTTP 503。**

用 `kubectl -n "$WS_NS" logs deployment/jiuwenswarm-agent-runtime --tail=100` 查看运行时日志。按请求时间和会话编号核对调度记录，结合 `kubectl -n "$WS_NS" get pods -o wide` 确认对应实例的状态。运行时可能复用已有 Pod。

- `no routing scope matches` 表示没有匹配的调度范围。检查运行时模板、助手标识和路由规则。若日志显示模板数或调度范围数为 0，先检查管理面配置是否已同步。
- `reached max_pods` 表示已匹配调度范围，但该范围的执行实例数已达上限。检查现有实例、调度范围并发上限 `scope_concurrency` 和单个 Pod 并发上限 `pod_concurrency`。执行 Pod 数量上限为前者除以后者再向上取整。

**常驻服务全部就绪，首次对话时执行 Pod 却报 `ImagePullBackOff`。**

执行 `kubectl -n "$WS_NS" describe pod <执行Pod名>`，从事件中找到失败的镜像全名和实际调度节点。到该节点核对本地镜像、标签和拉取策略，特别检查 `conf/agentserver.json` 中的 AgentServer 和 JiuwenBox 镜像。

本例明确设置 `CLUSTER_TYPE=k8s` 和 `SANDBOX_TYPE=off`。在 0.0.17g 的 `k8s` 模式下，省略沙箱开关或将其留空会默认启用 JiuwenBox。需要沙箱时按第 6.1 节补齐镜像。仅需文本对话时显式设置 `off`，更新运行时模板并确认助手已使用新模板。

### 7.3 扩展服务

**对话模型可用，向量接口却返回 HTTP 404。**

请确认所配置的服务提供向量模型，并核对请求路径。对于兼容 OpenAI 向量接口的服务，请检查服务地址和接口路径拼接后是否缺少或重复了 `/v1`。

**能搜索技能，为什么安装失败？**

检查安装接口响应中的 `success` 字段。若值为 `false`，请从执行实例所在网络检查下载地址、主机白名单和访问权限。若下载服务日志出现 `NoSuchBucket`，请核对对象存储桶的名称和路径，确认目标版本的安装包已上传，再重新安装并查询已安装列表。

**沙箱已经就绪，为什么脚本执行失败？**

| 错误信息 | 处理方法 |
| --- | --- |
| `failed to spawn command`，同时 JiuwenBox 日志出现 `bind_mounts: skipping` | 检查源目录是否存在，再核对沙箱挂载路径和脚本工作目录。此时解释器可能尚未启动 |
| `ModuleNotFoundError: No module named 'requests'` | 在实际执行任务的沙箱中检查 Python 版本和依赖安装位置。手工安装到单个容器的依赖不会自动出现在新实例中。将依赖预装到镜像，或通过离线挂载提供依赖并配置 Python 搜索路径，随后新建执行实例并重新运行导入命令 |
