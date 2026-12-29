# JiuwenSwarm 企业轻量版

为提供不依赖大规模集群资源即可一键拉起的 JiuwenSwarm 企业版环境，我们提供了jiuwenswarm 企业版的**轻量单机部署(lite)**，下称 JiuwenSwarm 企业轻量版或轻量版。 一台机器(Windows Git Bash 或Linux)可拉起企业版全套服务——管理面(identity/manager/manager_web)、运行面(runtime/gateway)、用户面(user_backend/user_web)与 mock 模型,无 Docker / K8s / Redis 依赖。 服务代码从 git 仓自动克隆到 `run/repos/`,每服务独立 venv、 独立日志、 独立 pid;`./deploy.sh init` 一键从空机器到可聊天。

运行面启动时自动生成一份临时服务凭据。仅 Gateway 接收明文 Token，Runtime 和标准 AgentServer 子进程仅接收其 SHA-256 摘要（`JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`）。已有播种模板无需修改。升级时使用配套版本的三个仓库，通过运行面脚本一起停止、启动 Gateway 和 Runtime。不要单独启动其中一个进程或把凭据写到模板、命令行或日志中。

设计与实现记录见 `.agents/agent-docs/features/F_20261209_1825_jiuwenswarm-ee-lite-deploy.md`。

## 前置

- Git Bash(本脚本集的运行环境)
- uv(各服务 venv 用 `uv sync` 各自同步;默认清华源 + PyPI 补充源)
- Node.js ≥ 18(前端构建，如果仅执行 `./deploy.sh smoke` 不需要安装 Node.js )
- 三个服务仓不用手动准备:首次执行自动克隆到 `run/repos/` 下
  (agent-runtime / agent-gateway / jiuwenswarm 的 develop 分支浅克隆)

## 快速开始

```bash
cd deploy/jiuwenswarm-ee-lite
./deploy.sh init            # 一键:清场→克隆→同步→构建→全栈→播种绑定→聊天验证
```

`init` 完成即**可用状态**(空机器到能聊天,约 10 分钟;重复执行=清场重建):
- 管理面前端 http://127.0.0.1:19003(登录 admin/admin)
- 用户面前端 http://127.0.0.1:19012(登录 user1/user1,mock 模型可聊天)

聊天验证(日常单独验证用,init 已含):

```bash
bash 60-seed.sh && bash 61-chat.sh   # 收到 chat.final 即全链打通
./deploy.sh verify                   # 基础 chat 链路 e2e(WS 准入/聊天/pod;全部用例由 smoke 跑)
```

## deploy.sh 命令与参数

| 命令 | 作用 |
|---|---|
| `./deploy.sh init` | 一键初始化:90-stop 清场→克隆→同步→构建→全栈→**bind**→聊天验证(有界重试 4 次)。 |
| `./deploy.sh smoke` | 一键冒烟自检:同 init 但**不含前端构建**(无需 nodejs);跑完后接 `verify` 全绿即系统可用 |
| `./deploy.sh up` | 运行面拉起:mock LLM(:65501)+ runtime(:8091)+ gateway(:19000) |
| `./deploy.sh down` | 停运行面(按端口树杀,含 pod 子树) |
| `./deploy.sh manager up` | 管理面+用户面拉起:identity(:8770)/ manager(:8765)/ manager_web(:19003)/ user_backend(:19013)/ user_web(:19012) |
| `./deploy.sh manager down` | 停管理面+用户面 |
| `./deploy.sh bind` | 配置绑定:播种实例链(实例/模型模板/Agent 与运行时模板发布/资源绑定/**集群发布下发**/授权/cluster_identity;运行时模板单 pod 并发 20、scope 400)——up+manager up 之后差的就是它;幂等,每次重建实例链 |
| `./deploy.sh verify` | 端到端校验(基础套件):WS 准入握手/全链聊天/pod 拉起——快速确认链路可用;全部用例(含多租/契约/绑定)由 smoke 执行 |
| `./deploy.sh status` | 一次性状态:8 服务(平面/PID/端口/HTTP)+ agentserver pod(scope/空闲/会话) |
| `./deploy.sh status --watch` | 同上,每秒整屏刷新;`-w` 缩写,Ctrl+C 退出 |

## 服务拓扑

```
浏览器 → manager_web :19003 (管理面前端)
       → user_web :19012 (enterprise app_web;数据面隧道)
         → user_backend :19013 (enterprise_backend:鉴权+视图准入+代理)
           → gateway :19000 (企业 Web 网关;runtime 客户端)
             → runtime :8091 (会话编排;按需 spawn agentserver 子进程)
identity :8770 (JWT)   manager :8765 (管理面 API)   mock LLM :65501
```

| 服务 | venv | 端口 |
|---|---|---|
| identity | `run/repos/agent-runtime/applications/manager/identity_center/.venv` | 8770 |
| manager | `run/repos/agent-runtime/applications/manager/manager_server/.venv` | 8765 |
| runtime | `run/repos/agent-runtime/applications/agent_runtime/.venv` | 8091 |
| gateway | `run/repos/agent-gateway/.venv` | 19000 / 19001 |
| agentserver ×N(pod 子进程) | `run/repos/jiuwenswarm/.venv` | 动态 |
| user_backend / user_web | `run/repos/jiuwenswarm/.venv` | 19013 / 19012 |
| manager_web | `run/repos/agent-runtime/applications/manager/manager_server/.venv` | 19003 |

## 目录

```
deploy.sh        # 唯一使用入口(见上文命令表)
config/env.sh    # 端口/仓路径/账号(全部 env 可覆盖)
lib/process.sh   # 脚本基建:日志/并行任务/进程管理/健康等待
lib/services.sh  # 服务编排:启动函数/就绪等待/视图供应/状态渲染
pod_shim/        # agentserver 兼容垫片(sitecustomize:sqlite 放行/team store/stdout 静音)
tools/           # python 辅助:seed_instance / mock_llm / chat_ws / ws_probe
00~90-*.sh       # 内部实现脚本(deploy.sh 等价流程的分步版,一般直接用 deploy.sh)
run/             # 运行产物层(整个入 .gitignore):repos=三仓克隆, data=库/工作区/pod, logs, pids
```

## dev 模式(挂载宿主机检出调试)

配置优先级从高到低:`.env.custom` 打开注释的赋值 > 环境变量(export) > 内置默认(product)。
环境变量方式(CI 推荐,无需改文件):

```bash
MODE=dev RUNTIME_CODE_PATH=../.. ./deploy.sh smoke
```

或编辑 `.env.custom`(全部默认注释;打开注释即无条件覆盖环境变量):

```
MODE=dev                    # dev / product 总开关
RUNTIME_CODE_PATH=...       # 三仓各自独立:设了=定向到该检出,留空=仍走 run/repos/ 克隆+同步
GATEWAY_CODE_PATH=...
SWARM_CODE_PATH=...
```

- `RUNTIME_CODE_PATH` 覆盖整个 agent-runtime 仓——runtime、identity、manager、
  manager_web 一并定向(同一仓)
- 路径可绝对可相对(相对按 lite 目录解析,如 `../../` 指向本 monorepo 根;
  工具会统一转为绝对路径)
- dev 且设了路径的仓:克隆/更新跳过,**uv sync 照常执行**(幂等增量,各仓
  用各自 uv.lock;CI 上 dev 模式同样自给自足,无需手动 sync)
- 仅 gateway 是 dev 检出时,pod 内 sdk 改为 editable 挂向该检出


## Docker 运行

docker运行命令参考：

```bash

docker run -d --name <<CONTAINER_NAME>> --init -p <<MANAGER_PORT>>:19003 -p <<USER_PORT>>:19012 -v <<RUN_DIR>>:/opt/jiuwenswarm-ee-lite/run -v <<UV_CACHE_DIR>>:/opt/uv-cache <<IMAGE_ADDR>>

示例：docker run -d --name lite --init -p 19003:19003 -p 19012:19012 -v lite-run:/opt/jiuwenswarm-ee-lite/run -v lite-uv-cache:/opt/uv-cache swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-tool-amd64:0.0.1

```

参数说明：
- CONTAINER_NAME：必配，容器命名
- MANAGER_PORT：必配，管理面端口号
- USER_PORT：必配，用户面端口号
- RUN_DIR：选配，运行产物路径
- UV_CACHE_DIR：选配，UV依赖路径
- IMAGE_ADDR：必配，镜像地址

PS：同一个机器CONTAINER_NAME、MANAGER_PORT、USER_PORT避免冲突，冲突会启动失败

提供两种镜像：TOOL镜像和SNAPSHOT镜像

|镜像|TOOL镜像|SNAPSHOT镜像|
|-|-|-|
|Dockerfile|Dockerfile.tool|Dockerfile.snap|
|镜像预置|运行环境+部署工具|运行环境+部署工具+特定版本服务源码+服务依赖|
|容器启动|从零开始执行 ./deploy.sh init(克隆最新代码+同步+构建+绑定)|直接启动服务及初始配置，执行up+bind命令|
|适用场景|直接使用镜像环境，构建主线最新企业轻量版本，适用于主线代码验证等场景|快速搭建企业轻量版本，适用于快速搭建演示环境等场景|
|启动时长|20分钟左右|1分钟左右|
|AMD64镜像地址|swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-tool-amd64:0.0.1a261224|swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-snapshot-amd64:0.0.1a261224|
|ARM64镜像地址|swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-tool-arm64:0.0.1a261224|swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-snapshot-arm64:0.0.1a261224|

### 场景举例
场景一：快速搭建企业版本，体验企业版本能力，或用于演示
执行如下命令：

```bash

# 服务启动
docker run -d --name lite --init -p 19003:19003 -p 19012:19012 swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-snapshot-amd64:0.0.1a261224

# 查看启动状态
docker logs -f lite

```

场景二：体验最新主线版本企业版，或验证主线版本是否可用

```bash

# 服务启动
docker run -d --name lite --init -p 19003:19003 -p 19012:19012 swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-tool-amd64:0.0.1a261224

# 查看启动状态
docker logs -f lite

```

场景三：验证主线版本是否可用，并可持续跟随主线代码更新

```bash

# 服务启动
docker run -d --name lite --init -p 19003:19003 -p 19012:19012 -v lite-run:/opt/jiuwenswarm-ee-lite/run   -v lite-uv-cache:/opt/uv-cache swr.cn-north-4.myhuaweicloud.com/openjiuwen/jiuwenswarm-ee-lite-tool-amd64:0.0.1a261224

# 查看启动状态
docker logs -f lite

# 更新主线代码并启动服务
docker restart lite

```

以及更多适用于研发的场景，比如某个仓库使用个人仓替代，或使用本地代码库替代等等，都可以使用TOOL镜像搭配docker操作完成。

### 能力介绍

JiuwenSwarm 企业轻量版主要用于快速演示体验和快速功能验证使用，当前能力如下：

- 服务架构：轻量版具备完整版的主要服务框架，包括：管理面前后端、用户面前后端、gateway、runtime、agent server
- 初始配置：已在部署阶段将管理面与运行面进行绑定，可在管理面看到基于进程的运行时模板，以及在集群管理中看到运行面集群，并进行管理
- 配置下发：如管理面的预置模型为mockLLM，可**修改预置模型为真实模型，并在用户面进行聊天验证**
- 多租编排：管理面进行用户管理、Agent编排、运行时编排，用户面可生效
- 资源弹性：进入容器，执行./deploy.sh status -w，可在用户面聊天时看到服务进程的弹性能力
- 不具备的能力：Team特性、专家团特性、沙箱、HTTPS、TLS、大流量压测