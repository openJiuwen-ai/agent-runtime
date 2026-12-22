# 部署

## 它在集群里的位置

```
浏览器 → gateway ──HTTP/SSE──→ jiuwenswarm-multi-harness Pod ←按需拉起── agent-runtime
                                      │
                                      └─ 每个会话一个厂商 CLI 子进程（Claude Code / Codex）→ 模型端点
```

和原生 agent-server 平级：agent-runtime 按"容器 + 模板 + 作用域"三段配置把它拉起来，
gateway 按作用域的路由规则把某些用户的会话发给它。对 agent-runtime 和 gateway 都不用
改代码。

## 构建镜像

用 `docker/jiuwenswarm-ee/build-multi-harness.sh`。脚本按 `--provider` 选厂商 CLI，用 ARG
默认值控制装哪个 CLI，**共用一个 Dockerfile**：

| provider | 厂商 CLI | 钉的版本 | CLI 二进制名 |
|---|---|---|---|
| `claudecode`（默认） | `@anthropic-ai/claude-code` | 2.1.332 | `claude` |
| `codex` | `@openai/codex` | 0.175.0 | `codex` |
| `dsh` | `@deepseek-ai/dsh` | 0.2.2-rc.5 | `dsh` |

三种 provider 共用 `Dockerfile.multi-harness`，区别只在 `--provider` 给 ARG 设的默认值（包名、
版本、二进制名）；想覆盖 CLI 版本等用 `--build-arg K=V` 透传，优先级高于 `--provider`。
Dockerfile 要拷贝整个仓库，所以构建上下文必须是仓库根——脚本按自己的位置推算，在哪个目录调用都行。

基础镜像默认是 `jiuwenswarm-base:local`，也就是本机按 `base/Dockerfile.base` 构建出来的那份。
还没有的话先在仓库根目录构建：

```bash
docker build -f docker/jiuwenswarm-ee/base/Dockerfile.base -t jiuwenswarm-base:local .
```

要用别的基础镜像，给脚本加 `--base <镜像>`。

和本仓其它服务镜像唯一的区别：**要装厂商 CLI**。外挂 CLI 型大厨本体是 node 程序，
而基础镜像只有 Python，所以镜像里补了 node。

CLI 的版本**各自钉死**（claudecode 钉 2.1.332、codex 钉 0.175.0、dsh 钉 0.2.2-rc.5）——适配器的帧格式是
对着这些版本抓包验证的，CLI 升级可能改帧格式，不要用 `latest`。

### 有公网 / 有 npm 镜像源

```bash
# claudecode（默认）
docker/jiuwenswarm-ee/build-multi-harness.sh <registry>/openjiuwen/jiuwenswarm-multi-harness-ocp-amd64:<tag>

# codex
docker/jiuwenswarm-ee/build-multi-harness.sh <registry>/openjiuwen/jiuwenswarm-multi-harness-codex-ocp-amd64:<tag> --provider codex

# dsh（脚本自动传 NODE_MAJOR=24，dsh 需 Node ≥ 24.9.0）
docker/jiuwenswarm-ee/build-multi-harness.sh <registry>/openjiuwen/jiuwenswarm-multi-harness-dsh-ocp-amd64:<tag> --provider dsh
```

要推到镜像仓库就加 `--push`。其余构建参数（`NPM_REGISTRY` 等）用 `--build-arg K=V` 透传。

CLI 那一层放在拷贝仓库之前，只取决于几个构建参数——改代码不会让它重下一百八十多 MB。

### 完全离线

先在有网的机器上把 CLI 的**两个**包下载到一个目录，连目录带进隔离环境，放在仓库根目录下：

```bash
npm pack @anthropic-ai/claude-code@2.1.332 \
         @anthropic-ai/claude-code-linux-x64@2.1.332 --registry https://registry.npmmirror.com
mkdir -p vendor/claude-code && mv anthropic-ai-claude-code-*.tgz vendor/claude-code/
```

再构建，`--offline` 给相对仓库根的目录：

```bash
# claudecode
docker/jiuwenswarm-ee/build-multi-harness.sh <registry>/openjiuwen/jiuwenswarm-multi-harness-ocp-amd64:<tag> \
  --offline vendor/claude-code

# codex
docker/jiuwenswarm-ee/build-multi-harness.sh <registry>/openjiuwen/jiuwenswarm-multi-harness-codex-ocp-amd64:<tag> \
  --provider codex --offline vendor/codex
```

claudecode 必须是两个包：主包里没有可执行文件，它靠 optionalDependencies 按平台去拉
linux-x64 那个包（原生二进制，约 180 MB）。只给主包的话离线下装不上。

codex 同样是两个包，但平台包名是 npm 别名，`npm pack` 时要写全：

```bash
npm pack @openai/codex@0.175.0 \
         @openai/codex-linux-x64@0.175.0-linux-x64 --registry https://registry.npmmirror.com
mkdir -p vendor/codex && mv openai-codex-*.tgz vendor/codex/
```

codex 的 linux-x64 包是 Rust 原生二进制（约 393 MB），比 claudecode 大一倍，离线镜像
也会大出这么多。两种装法都实测过。

离线构建有一个代价：离线包留在镜像的一层里删不掉，所以镜像比走镜像源的大 180 MB 左右。
构建环境能联网就用上面那条；真正的气隙环境更常见的做法是"有网的机器构建好、导出镜像、
再导入集群"。

> 镜像最后一步以运行身份（非 root）跑厂商 CLI 的 `--version`（claudecode 是 `claude --version`，
> codex 是 `codex --version`，dsh 是 `dsh --version`）。装歪了、家目录不可写，都会在 **构建时**失败，而不是等到第一次
> 对话才报错。

### 不推仓库，直接导入某个节点

只在单节点上试的时候，可以把镜像直接灌进那个节点的 containerd。Pod 用
`imagePullPolicy: IfNotPresent`，kubelet 发现已存在就不会再去拉：

```bash
docker save <镜像> | ctr -n k8s.io images import -      # 两 GB 出头，约 50 秒
```

导入之前先确认那个节点的 containerd 是稳的——云平台的节点守护进程一旦认为 containerd
不健康就会重启它，导入会被中途掐断：

```bash
systemctl show containerd -p ActiveEnterTimestamp        # 是不是"刚刚"才启动的
```

真机上踩过：节点的 `/dev/null` 被换成了普通文件，守护进程的健康检查因此失败，containerd
每 140 秒被重启一次，第一次导入就是这样断掉的。把它重建成设备节点能止住重启，但那个文件
后来又被换掉过，原因没有追查。
每 140 秒被重启一次，第一次导入就是这样断掉的。

## 登记：让 agent-runtime 认识并拉起它

配置是一份 `config_sync` 载荷，`containers` / `templates` / `scopes` 三段。样例见
`deploy/config_sync.example.json`：它**只含新增的三项**，取值都是能通过校验的示例值，
按环境改。解析器拒绝任何未知键（包括说明性的键），所以样例里没有注释。

往样例的三个位置填好值之后，把这三项**并进环境现有的载荷**，不要拿它整份替换。

### 最要紧的一条：它是全量替换

三段一起来，**载荷里没有的就会被撤掉**——不只是配置记录，连带那个作用域下的 Pod 也会被
"优雅下线"（给 60 秒把已有会话跑完，然后删 Pod）。

所以往一个已经在跑的环境里加东西，载荷必须是"**当前生效的全部定义**原样带上 + 新增的"。
"当前生效"指 runtime 存储里的，不是部署套件渲染出来的文件，也不是管理面的默认模板：
这两份都可能滞后。真机上踩过——拿部署文件当基底合并，结果把管理面另外下发过的一组
服务配置（一个模板、两个容器、一个作用域）连同它的 Pod 一起撤掉了。

麻烦的是 **runtime 没有读取当前配置的接口**（只有 `config_sync` / `config_refresh` /
`cleanup` 等写入类接口）。当前配置的真源在管理面，所以稳妥的做法只有两条：

- **走管理面加**（界面或 API，逐条新增容器、模板、作用域）。推荐。
- 非要直接下发：先从管理面把当前的容器、模板、作用域**完整导出**，在它的基础上合并；下发后
  **立刻看返回值**——`templates_deleted` / `containers_deleted` / `scopes_deleted` /
  `routing_sunset` 在"只是新增"的场景下必须全为零或空，不是就说明删了东西，马上回退。

### 三项各是什么

| 段 | 作用 | 关键字段 |
|---|---|---|
| `containers` | 容器定义 | 端口恰一个 `name=sse`；`env` 放普通配置，凭据走 `envFrom.secretRef` |
| `templates` | 用哪个容器当主容器、起多少 | `main_container_id`、`pod_concurrency`、`volumes` |
| `scopes` | 谁的会话路由到这个模板 | `routing_rules`、`index` |

### 路由：让谁走 Claude Code 版

`routing_rules` 是一个布尔表达式字符串，但**条件只有 `字段 in (...)` / `not in (...)`
一种写法**，字段只有 `user_id` / `group_id` / `bot_id`：

```
user_id in ('user2')
group_id not in ('g1', 'g2') and (user_id in ('admin') or bot_id in ('b1'))
```

`==` 是非法的，下发时会被拒。空串表示通配。多个作用域按 `index` 升序、首个命中即止，
所以指向本运行时的作用域 `index` 要小于原生那个通配作用域的 `index`。

### 下发之前先离线校验

agent-runtime 解析载荷的函数是纯函数、无副作用。下发前拿它跑一遍，比在集群里试错便宜：

在 agent-runtime 仓根目录，用一个装了它依赖的解释器（比如本仓开发环境的那个）：

```bash
PYTHONPATH=applications/agent_runtime/src:service:foundation:management <python> -c \
  'import json, sys; from agent_runtime.session_manager.config_store import ConfigStore; ConfigStore._parse_payload(json.load(open(sys.argv[1]))["rawdata"]); print("ok")' \
  <载荷文件>
```

它不光校验结构，连取值格式也校验：Secret 名、命名空间必须是合法的 k8s 资源名，
`routing_rules` 要能被表达式解析器读懂。

实测在这一步就被它拦下的问题：持久卷挂载上不能写 `subPath`；`routing_rules` 写成 `==`。

### 下发的三条路

| 路 | 做法 | 适用 |
|---|---|---|
| 管理面界面（推荐） | 在"运行时模板"页导入 JSON，再到实例的"运行资源"里添加一条 | 持久，逐条新增，不会误删已有的；步骤见下 |
| 部署套件 | 把载荷渲染进 ConfigMap `jiuwenswarm-manager-runtime-defaults`，管理面启动时读它、**只补缺失的**条目 | 新环境首次铺底；对已有的条目不生效 |
| 直接调 runtime | `POST http://<agent-runtime 服务>:8091/api/session/config_sync` | 全量替换，风险见上；而且管理面下一次保存就会把它冲掉。只适合能确认"当前配置是什么"的场合 |

### 持久卷上的目录要先建好

镜像以非 root（uid 1000）运行。把工作目录放到挂载卷上时，卷里的那个目录必须归它
所有，否则**启动即失败**（日志会直说是这个原因）。新挂的卷根目录通常归 root，先替它
把目录建好：

找一个挂着这块卷、以 root 运行的 Pod 替它建。开发部署里最现成的是原生 agent-server
的 Pod（它把同一块卷挂在 `/home/app/.jiuwenswarm/profile`）：

```bash
kubectl -n <ns> exec <agentserver Pod> -c jiuwenswarm-agentserver -- \
  sh -c 'mkdir -p /home/app/.jiuwenswarm/profile/multi-harness \
         && chown 1000:0 /home/app/.jiuwenswarm/profile/multi-harness'
```

也有的环境卷根目录本身就是全局可写的（`wmq` 的开发部署就是这样），那不建也能起来——
但别依赖这一点，换一块卷就不成立。

契约不允许在持久卷挂载上写 `subPath`，所以做法是把卷挂在一个父目录，工作目录用它的
子目录。

### 走管理面登记的三步

管理面里**没有"作用域"这个概念**，路由来自"运行资源"。完整流程：

1. **导入运行时模板**："运行时模板"页 → "导入配置" → 选 JSON 文件。它只导文件里的**第一个**
   模板，容器 id 会被换成新的并新建一行（纯追加）；文件里的 `scopes` 段只随模板保存，不会
   变成路由。所以给管理面导入的文件里只放一组定义。
2. **添加运行资源**：实例详情 → "运行资源" → "添加运行时" → 运行时模板选刚导入的那个，
   "授权范围"选谁可以用，"优先级"填一个整数（越小越优先，同一集群里启用中的不能重复）。
   这一步才决定路由：授权范围翻成路由规则，优先级翻成作用域的排序。
3. **让用户面看得到 Agent**：在管理面配置 Agent 模板并授权给用户。这一步不做，用户登录后
   会看到"No Agent is available for this account"。

要知道的一点：管理面每次保存都会把库里**全部**运行资源投影出去，同样是对 runtime 的全量
替换。所以直接下发给 runtime 的东西活不过管理面的下一次保存。

### 换命名空间时

文件里有两个值跟着命名空间走，换地方部署时要一起改：

- **模型令牌的 Secret**（`jiuwenswarm-multi-harness-model`）——每个命名空间都要建一份。
  缺了 Pod 起不来，报 `CreateContainerConfigError`，事件里写着 `secret … not found`。
- **网关库名**（`GATEWAY_DB_NAME`，形如 `gateway_wmq-<后缀>`）——看该命名空间里
  `jiuwenswarm-agentserver-env` 这个 ConfigMap 的同名键。**错了不会报错**：几个命名空间共用
  一个数据库实例，检查点和会话历史会静默写进别的部署的库。

其余的值（持久卷名、存数据库口令的 Secret、库的主机端口用户）不随命名空间变。

## 凭据与模型端点

厂商 CLI 的凭据和端点**只认环境变量**：适配器启动 CLI 时刻意不让它加载机器上的本地
配置（`--setting-sources ""`），企业形态下配置只应来自宿主。

### Claude Code

| 变量 | 放哪 |
|---|---|
| `ANTHROPIC_AUTH_TOKEN` | Secret，经 `envFrom.secretRef` 注入 |
| `ANTHROPIC_BASE_URL`、`ANTHROPIC_DEFAULT_OPUS_MODEL` 等 | `env` |

文件工具（`Read`、`Write`、`Edit`）只认租户目录，碰外面的路径直接被拒绝，不发审批，和
`permission_mode` 无关。这是适配器写死的，不是配置项。租户确实要读工作目录之外的共享目录，
在 `MULTI_HARNESS_PROVIDER_OPTIONS` 的 `add_dirs` 里加。shell 命令不受这条限制，仍按
`permission_mode` 走审批；选 `bypassPermissions` 等于 shell 命令完全不问。

Claude Code 的工作目录就是租户目录，一个租户的所有会话共用。它的配置和对话记录在租户目录下的
`.claude-home/` 里，每个租户一份，适配器启动 CLI 时自己指定；给 Pod 设的 `CLAUDE_CONFIG_DIR`
不会传给 CLI。

别在 `setting_sources` 里放开 `user`：`CLAUDE_CONFIG_DIR` 里一份 `settings.json` 就能用
`additionalDirectories` 把别的租户目录加成工作目录。默认不放开，没有这条路。

### Codex

Codex 的第三方端点必须走 `config.toml` 的 `[model_providers.<id>]`，codex 不认
`OPENAI_BASE_URL` 环境变量。适配器在每次会话开始时创建临时 `CODEX_HOME` 并写好
`config.toml`，`api_base` 从 `MULTI_HARNESS_PROVIDER_OPTIONS` 读，`api_key` 从
Secret 注入的 `OPENAI_API_KEY` 读（和 claudecode 的 `ANTHROPIC_AUTH_TOKEN` 对齐）。

`MULTI_HARNESS_PROVIDER_OPTIONS` 只写 `model` 和 `api_base`（URL 不算敏感信息）：

```json
{"model": "GLM-5.2", "api_base": "https://your-endpoint/v1"}
```

`api_key` 走 Secret 直接注入：

| 变量 | 放哪 |
|---|---|
| `OPENAI_API_KEY` | Secret，经 `envFrom.secretRef` 注入 |

适配器的 `build_env` 会剥掉 pod 环境里所有 `CODEX_*` 前缀变量（防开发机污染），
但**不剥 `OPENAI_*`**——所以 Secret 注入的 `OPENAI_API_KEY` 原样穿透，不需要间接引用。
口令类环境变量不传给子进程（见下面"子进程环境"），`OPENAI_API_KEY` 是 codex 自己调模型用的，
不在此列。


### DSH

DSH 的端点和模型覆盖走 `cordis.patch.yml`（写在临时 `DSH_HOME` 下），凭证走环境变量。
和 codex 不同：DSH 认 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` 环境变量（codex 不认
`OPENAI_BASE_URL`，必须走 config.toml）。harness 的 `build_env` 会把 Secret 注入的
`OPENAI_API_KEY` 映射成 `DEEPSEEK_API_KEY`，`api_base` 从 `MULTI_HARNESS_PROVIDER_OPTIONS`
取并设成 `DEEPSEEK_BASE_URL`。

`MULTI_HARNESS_PROVIDER_OPTIONS` 写 `model`、`api_base` 和 `max_tokens`：

```json
{"model": "GLM-5.2", "api_base": "https://your-endpoint/v1", "max_tokens": 131072}
```

- `model`：覆盖 `cordis.patch.yml` 里 `agent-default-model` 的 `config.model`。
- `api_base`：设成 `DEEPSEEK_BASE_URL` 环境变量。
- `max_tokens`：**接第三方模型时通常要配**。DSH 的 `dsh-llm-deepseek` plugin 默认
  `maxTokens=256000`（`dsh-llm-deepseek/src/defaults.ts` 的 `DEFAULT_MAX_TOKENS`），
  这对 DeepSeek 自家模型 OK，但接 GLM 等第三方模型时常常超端点上限（GLM-5.2 是 131072）。
  非空时写进 `cordis.patch.yml` 的 `llm-deepseek.config.maxTokens`。**默认 None：不覆盖**，
  接第三方模型时宿主应显式配。

`api_key` 由 Secret 直接注入：

| 变量 | 来源 |
|---|---|
| `OPENAI_API_KEY` | Secret，经 `envFrom.secretRef` 注入 |

harness 的 `build_env` 会剥掉 pod 继承来的 `DSH_*` 前缀变量，并把 `OPENAI_API_KEY`
映射成 `DEEPSEEK_API_KEY`。和 codex / claudecode 对称，Secret 只注入 `OPENAI_API_KEY`
一个名字，harness 内部翻译成各家私有变量名。口令类环境变量不传给子进程（见下面
"子进程环境"），这两个调模型用的不在此列。

## 两个必须对齐的数字

### 并发上限

编排层的 `pod_concurrency` 管的是**会话数**，它看不见一个会话背后拖着几个子进程。
而本 runtime 的闸门按**子进程数**算（依据是 harness 卡片申报的资源画像）。两边不对齐
就会出现「编排层放行、进程层拒绝」的拉扯。所以：

```
templates[].pod_concurrency  ≈  env.MULTI_HARNESS_MAX_SUBPROC
```

### 续跑

Claude Code 的对话状态在它自己的本地会话记录里，检查点只存会话标识。Pod 重建后记录
要是没了，续跑会退化成新开一个会话（上下文没了，但不会报错）。要让上下文活得比 Pod
久，把两样东西都放到持久卷上：检查点走共享 Gateway DB（`GATEWAY_DB_*`），会话记录在
`MULTI_HARNESS_WORKSPACE/<前缀><租户键>/.claude-home/` 里，所以 `MULTI_HARNESS_WORKSPACE`
要落在持久卷上。

没配 `GATEWAY_DB_HOST` 时检查点和历史都只在进程内，启动日志会明确告警。**配了却连不上
驱动则启动失败**，不悄悄降级——镜像里的 SQLAlchemy 比开发机新，异步支持成了可选安装项，
这个坑真机上踩过。

### 租户

运行时按 gateway 发来的请求头认租户：`X-User-Id`、`X-Bot-Id`，组织非空时还有 `X-Group-Id`。
工作目录是 `MULTI_HARNESS_WORKSPACE/<前缀><租户键>/`（codex=`codex_`、claudecode=`claude_`、dsh=`dsh_`），一个租户的所有会话共用；历史、检查点和
会话表也按租户分开。租户键是 `md5("{group_id}::{bot_id}::{user_id}")`，和原生 agent server
一样。

- 用户或机器人缺了，涉及会话的请求一律回失败信封（错误码 `UNAUTHORIZED`）；健康检查和推送
  通道不要身份。所以运行时只能让 gateway 访问，直接 curl 调试时记得带上这两个头。
- 没有组织的用户不带 `X-Group-Id`，组织按 `default` 算。
- 从按会话分目录的旧版本升上来之后，旧版本写下的历史和检查点读不到了（它们留在原来的
  `agent_id` 名下），旧的 `<根>/<会话 id>` 目录也不再使用。
- 租户目录名带上前缀之后，旧的 `<根>/<租户键>/` 目录不再使用。Claude Code 升级前的对话记录
  留在原来给 Pod 设的 `CLAUDE_CONFIG_DIR` 里，这些会话续不上，按新开处理。

### 子进程环境

厂商 CLI 的子进程不继承宿主环境里名字像口令的变量：变量名里有 `PASSWORD`、`SECRET`、
`TOKEN`、`CREDENTIAL`、`API_KEY`、`ACCESS_KEY` 的都不传，平台 Secret 里的口令都在此列。
三家适配器一样。各家调模型用的凭据照常传（`ANTHROPIC_AUTH_TOKEN`、`OPENAI_API_KEY`）。

- 以后新增口令变量，名字里要带上这些词，否则会漏给子进程。
- 子进程确实要用的口令类变量（比如租户代码要读的），在 `MULTI_HARNESS_PROVIDER_OPTIONS`
  的 `env` 里显式写，那里是原样传的。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MULTI_HARNESS_PROVIDER` | `claudecode` | 用哪个大厨 |
| `MULTI_HARNESS_PROVIDER_OPTIONS` | 空 | 大厨的私有配置，一段 JSON。例如 `{"permission_mode": "default"}`；拼错键启动即报错 |
| `MULTI_HARNESS_AGENT_ID` | `multi-harness` | 本进程服务的逻辑智能体；检查点和历史按它分作用域 |
| `MULTI_HARNESS_PORT` | `8080` | 监听端口，与 `ports[].containerPort` 一致 |
| `MULTI_HARNESS_WORKSPACE` | 临时目录 | 租户工作目录根 |
| `MULTI_HARNESS_MAX_SUBPROC` | `32` | **子进程预算，外挂 CLI 型大厨的真实约束** |
| `MULTI_HARNESS_MAX_RSS_MB` | `16384` | 估算内存预算 |
| `MULTI_HARNESS_MAX_SESSIONS` | `64` | 会话数兜底上限 |
| `MULTI_HARNESS_IDLE_TTL` | `1800` | 会话空闲回收秒数，**不允许小于 60** |
| `GATEWAY_DB_*` | — | 共享库，存检查点和会话历史 |
| `CLAUDE_CONFIG_DIR` | 不用设 | Claude Code 的配置和对话记录在租户目录下的 `.claude-home/` 里，由适配器指定；给 Pod 设了这个变量也不会传给 CLI |

## 自检

```bash
curl -s http://<pod>:8080/api/v1/health
```

```json
{"ok": true, "capacity": {"sessions": 1, "subprocesses": 1,
                          "max_subprocesses": 16, "rss_mb": 350, "...": "..."}}
```

`ok` 必须为真：gateway 连接时就看它。启动日志里 `checkpoint_durable` / `history_durable`
说明持久化到底有没有生效。

想确认"这个镜像到底能不能用"，对一个在跑的 runtime 打一遍整条链路（会真调模型）：

```bash
python3 tests/live/e2e_http.py http://<pod 的地址>:8080
```


## 对外端点

gateway 可能调用的端点有两百多个，这里只实现了对话要用的几个；其余一律回"本运行时
不提供"的失败信封。

| 端点 | 用途 |
|---|---|
| `GET /api/v1/health` | 探针 |
| `GET /api/v1/events/stream` | 服务端推送，首帧 `gateway.push_ready` |
| `POST /api/v1/sessions` | **gateway 第一次对话前必调** |
| `GET /api/v1/sessions`、`GET\|DELETE /api/v1/sessions/{id}`、`POST …/actions/switch` | 会话列表、元数据、删除、切换 |
| `GET /api/v1/sessions/{id}/history[/stream]` | 历史回放 |
| `POST /api/v1/chat/completions` | 对话（`chat.send`） |
| `POST /api/v1/chat/{id}/actions/interrupt` | 停止 |

三条来自 gateway 实现的硬规矩：

- 一元响应是 `{request_id, ok, data|error}` 信封，`ok` 缺省算失败。
- **不返回 5xx / 429**：gateway 见到就换一个副本重试。出错也回 200 加失败信封。
- 流式请求一定以一个 `is_complete` 的帧收尾。

身份走 `X-Request-Id` / `X-Channel-Id` / `X-Session-Id` 头，请求体只放业务参数；
流式与否看 `Accept: text/event-stream`。

## 当前不支持

- **工具审批界面**。审批的协议两头（CLI ↔ 本运行时）已验证打通，但还没接到 Web 界面。
  现在需要审批的工具调用会被拒绝，模型会看到拒绝原因并照此回答；不需要审批的只读工具
  照常可用。
- **工具卡片**。工具执行期间界面上只有一行"正在做什么"的状态提示，没有完整的调用卡片。
- 历史一次最多回放最近 200 条记录。
