# 部署

## 构建镜像

Dockerfile 在 `docker/jiuwenswarm-ee/Dockerfile.multi-harness`，在**仓库根目录**构建
（构建上下文需要包含整个仓库）。

和本仓其它服务镜像唯一的区别：**要装厂商 CLI**。外挂 CLI 型大厨本体是 node 程序，
而基础镜像只有 Python，所以镜像里补了 node。

### 有公网 / 有 npm 代理

```bash
docker build -f docker/jiuwenswarm-ee/Dockerfile.multi-harness \
  --build-arg BASE_IMAGE=<基础镜像> \
  --build-arg NPM_REGISTRY=https://registry.npmmirror.com \
  --build-arg CLI_VERSION=latest \
  -t <registry>/openjiuwen/multi-harness-runtime:<tag> .
```

### 完全离线

先在有网的机器上把 CLI 打包，连同仓库一起带进隔离环境：

```bash
npm pack @anthropic-ai/claude-code          # 产出 anthropic-ai-claude-code-<ver>.tgz
mkdir -p vendor && mv anthropic-ai-claude-code-*.tgz vendor/claude-code.tgz
```

再构建：

```bash
docker build -f docker/jiuwenswarm-ee/Dockerfile.multi-harness \
  --build-arg BASE_IMAGE=<基础镜像> \
  --build-arg CLI_TARBALL=vendor/claude-code.tgz \
  -t <registry>/openjiuwen/multi-harness-runtime:<tag> .
```

两条路产出的镜像是一样的，只是 CLI 从哪来不同。

> 镜像里有一步 `claude --version` 的构建期自检。装歪了会在**构建时**失败，而不是等到
> 第一次对话才报 "executable not found"——后者的排查成本高得多。

## 下发配置

`deploy/config_sync.example.json` 是模板，把尖括号占位换成实际值后 POST 给 runtime 的
`/api/session/config_sync`。

三条硬约束写在那份样例的注释里，出处是
`foundation/openjiuwen_runtime/foundation/config_contract/containers.py`（Manager 与
Runtime 共用的校验源）。最容易踩的两条：

- **主容器端口恰一个 `name=sse`**（原文称「gateway 直连契约」），可再加至多一个
  `name=http`，固定序 `[sse, http?]`。
- **主容器就绪探针恒 http，且不得给 timeout**（原文：「main 恒 http 且
  timeout=None（= 不支持，非未设置）」）。给了会被拒。

## 两个必须对齐的数字

### 并发上限

编排层的 `pod_concurrency` 管的是**会话数**，它看不见一个会话背后拖着几个子进程。
而本 runtime 的闸门按**子进程数**算（依据是 harness 卡片申报的资源画像）。

两边不对齐就会出现「编排层放行、进程层拒绝」的拉扯。所以：

```
templates[].pod_concurrency  ≈  env.MULTI_HARNESS_MAX_SUBPROC
```

Claude Code 实测每会话 1 个子进程、常驻约 203 MiB（卡片申报 350 MiB，偏保守）。

### 检查点存储

不配 `GATEWAY_DB_HOST` 时会退化成进程内存储——**重启和换副本都续不了跑**。
启动日志会明确告警，不是静默降级。

企业形态必须配上，因为 Claude Code 的对话状态在它自己的本地会话记录里，而
检查点只存会话标识；换了副本就找不到那份记录。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MULTI_HARNESS_PROVIDER` | `claudecode` | 用哪个大厨 |
| `MULTI_HARNESS_PORT` | `8080` | 监听端口，与 `ports[].containerPort` 一致 |
| `MULTI_HARNESS_WORKSPACE` | `/workspace` | 会话工作目录根 |
| `MULTI_HARNESS_MAX_SUBPROC` | `32` | **子进程预算，外挂 CLI 型大厨的真实约束** |
| `MULTI_HARNESS_MAX_RSS_MB` | `16384` | 估算内存预算 |
| `MULTI_HARNESS_MAX_SESSIONS` | `64` | 会话数兜底上限 |
| `MULTI_HARNESS_IDLE_TTL` | `1800` | 空闲回收秒数，**不允许小于 60** |
| `GATEWAY_DB_*` | — | 共享检查点库；不配则退化 |
| `ANTHROPIC_BASE_URL` | — | 模型端点；不配则用 CLI 自带登录 |

凭据走 `envFrom.secretRef`，不要写进模板。

## 自检

```bash
curl -s http://<pod>:8080/api/v1/health
```

返回体带当前容量占用，可以直接看闸门状态：

```json
{"ok": true, "capacity": {"sessions": 1, "subprocesses": 1,
                          "max_subprocesses": 16, "rss_mb": 350, ...}}
```

## 对外端点

| 端点 | 用途 |
|---|---|
| `GET /api/v1/health` | 探针 |
| `GET /api/v1/events/stream` | 服务端推送，首帧 `gateway.push_ready` |
| `POST /api/v1/sessions` | **gateway 第一次对话前必调** |
| `DELETE /api/v1/sessions/{id}` | 关会话并释放子进程 |
| `POST /api/v1/chat/completions` | 对话（`chat.send`） |
| `POST /api/v1/chat/resume` | 续跑（`chat.resume`） |

身份走 `X-Request-Id` / `X-Channel-Id` / `X-Session-Id` 头，请求体只放业务参数；
流式与否看 `Accept: text/event-stream`。这些都是 gateway 侧的约定，不是本 runtime
自己定的——详见 `DESIGN.md` 中「竖切对接真实 gateway 时纠正的两处契约」。
