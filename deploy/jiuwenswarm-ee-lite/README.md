# jiuwenswarm-ee-lite

jiuwenswarm 企业版的**轻量单机部署(lite)**:一台机器(Windows Git Bash 或
Linux)拉起企业版全套服务——管理面(identity/manager/manager_web)、运行面
(runtime/gateway)、用户面(user_backend/user_web)与 mock 模型,无 Docker /
K8s / Redis 依赖。服务代码从 git 仓自动克隆到 `run/repos/`,每服务独立 venv、
独立日志、独立 pid;`./deploy.sh init` 一键从空机器到可聊天。

设计与实现记录见 `.agents/agent-docs/features/F_20261209_1825_jiuwenswarm-ee-lite-deploy.md`。

## 前置

- Git Bash(本脚本集的运行环境)
- uv(各服务 venv 用 `uv sync` 各自同步;默认清华源 + PyPI 补充源)
- Node.js ≥ 18(前端构建)
- 三个服务仓不用手动准备:首次执行自动克隆到 `run/repos/` 下
  (agent-runtime / agent-gateway / jiuwenswarm 的 develop 分支浅克隆)

## 快速开始

```bash
cd deploy/jiuwenswarm-ee-lite
./deploy.sh init            # 一键:清场→克隆→同步→构建→全栈→播种绑定→聊天验证
```

`init` 完成即**可用状态**(空机器到能聊天,约 10 分钟;重复执行=清场重建,幂等):
- 管理面前端 http://127.0.0.1:19003(登录 admin/admin)
- 用户面前端 http://127.0.0.1:19012(登录 user1/user1,mock 模型可聊天)
- 管理面已绑定运行面集群(实例链 + mock 模型模板 + cluster_identity)

聊天验证(日常单独验证用,init 已含):

```bash
bash 60-seed.sh && bash 61-chat.sh   # 收到 chat.final 即全链打通
./deploy.sh verify                   # 七项断言的综合 e2e(含上条)
```

## Docker 运行(三镜像:base / tool / lite)

```bash
# base:只装基础软件(python/git/uv/node20/tini,不含项目代码——
#       代码由 tool/lite 子镜像构建期 COPY,每次构建都用最新仓库代码)
docker build -f docker/Dockerfile.base -t jiuwenswarm-ee-lite-base .

# tool:容器启动时从零执行 ./deploy.sh init(运行期克隆最新代码+同步+构建+绑定)
docker build -f docker/Dockerfile.tool -t jiuwenswarm-ee-lite:tool .
docker run -d --name lite --init   -p 19003:19003 -p 19012:19012 -p 19000:19000 -p 19001:19001   -p 8770:8770 -p 8765:8765 -p 8091:8091 -p 65501:65501   --dns 223.5.5.5 --dns 114.114.114.114   -v lite-run:/opt/jiuwenswarm-ee-lite/run   -v lite-uv-cache:/opt/uv-cache   jiuwenswarm-ee-lite:tool

# lite:构建期完成克隆/uv venv+sync/前端构建(锁定构建时刻的最新仓库代码),
# 容器启动只「拉服务+绑定」,数分钟可用,运行期零外网依赖
docker build -f docker/Dockerfile.lite -t jiuwenswarm-ee-lite:lite .
docker run -d --name lite --init   -p 19003:19003 -p 19012:19012 -p 19000:19000 -p 19001:19001   -p 8770:8770 -p 8765:8765 -p 8091:8091 -p 65501:65501   -v lite-run:/opt/jiuwenswarm-ee-lite/run   jiuwenswarm-ee-lite:lite
```

- 两者容器启动即自动初始化并常驻待命;`docker logs -f lite` 观察进度,
  `docker exec -it lite bash` 进容器,`docker exec lite ./deploy.sh verify` 七项 e2e
- 浏览器:管理面前端 :19003(admin/admin)、用户面前端 :19012(user1/user1)
- 容器内 `SYNC_SERIAL=1`(串行 sync 规避 DNS 抖动)、`BIND_HOST=0.0.0.0`(端口发布);
- mock 模型的"触发串→固定回复"映射表:`config/mock_llm_replies.json`(子串/`re:` 正则,每次请求热读)——为用例定制回复只改这个文件
  lite 镜像内还内置 `SKIP_PREP=1`(启动零克隆/零更新/零下载)
- 代码更新:重建对应镜像并重建容器——tool 重跑 init 拉最新 develop,
  lite 重 build 固化新的最新代码;`run/` 卷上的库状态保留,seed 幂等重建绑定

## deploy.sh 命令与参数

| 命令 | 作用 |
|---|---|
| `./deploy.sh init` | 一键初始化:90-stop 清场→克隆→同步→构建→全栈→**bind**→聊天验证(有界重试 4 次)。等价 `90-stop + (克隆/同步) + 01-build-web + up + manager up + bind` |
| `./deploy.sh smoke` | 冒烟自检:同 init 但**不含前端构建**(无需 nodejs);跑完后接 `verify` 全绿即系统可用 |
| `./deploy.sh up` | 运行面拉起:mock LLM(:65501)+ runtime(:8091)+ gateway(:19000) |
| `./deploy.sh down` | 停运行面(按端口树杀,含 pod 子树) |
| `./deploy.sh manager up` | 管理面+用户面拉起:identity(:8770)/ manager(:8765)/ manager_web(:19003)/ user_backend(:19013)/ user_web(:19012) |
| `./deploy.sh manager down` | 停管理面+用户面 |
| `./deploy.sh bind` | 配置绑定:播种实例链(实例/模型模板/Agent 模板+定义/**运行时模板**(单 pod 并发 20/scope 40)/授权/cluster_identity)——up+manager up 之后差的就是它;幂等,每次重建实例链 |
| `./deploy.sh verify` | 端到端校验:七项断言(服务存活/绑定落库/scope 并发参数/用户面 contexts/gateway WS 准入/全链聊天/pod 拉起),`SUMMARY OK` 即链路可用 |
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

## 每服务独立 venv 的意义

不同仓的开发节奏不同,依赖互相冲突(此前单 venv 需要 7 条 override 钉 SHA)。
拆分后每个仓用自己的 `uv sync` + 自己的 `uv.lock`——**本仓锁定的组合即本仓的
测试组合**,跨仓冲突在架构上消失。代价:跨服务的 Python import 不再可见
(agentserver 不能再 import agent_gateway 的包),相关能力须走 HTTP 契约。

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

编辑 `.env.custom`(不存在则全走 product 行为):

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

## 常见问题

- **pod 就绪超时(600s)**:检查 `run/logs/agentserver.log` 的 ImportError——多为
  jiuwenswarm 与 gateway/openjiuwen/foundation 的版本配对断裂(各仓 tip 演进
  不同步;10-sync 的顶升步骤会自动对齐 agent-gateway 与 foundation)
- **user_backend /ready 503**:检查 `USER_BACKEND_SQLITE_PATH` 是否正斜杠、
  manager.db 的 user_access_* 视图是否已供应(启动脚本自动供应)
- **/idp 登录 503**:identity 需 `MANAGER_WEB_PROXY_TARGET` 指向 manager
  (管理员守卫回调 authz/me)
- **30-start 后立刻聊天失败(握手无响应)**:gateway 扩展装配晚于 HTTP 就绪
  探针,重跑一次 61-chat 即可
