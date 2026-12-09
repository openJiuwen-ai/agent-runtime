---
id: 2026-12-09-jiuwenswarm-ee-lite-deploy
title: "jiuwenswarm 企业版 lite 单机部署:纯 shell 编排 + 三仓克隆 + 一键 init"
type: F
author: caoyuzhe
modules:
  - deploy
files:
  - deploy/jiuwenswarm-ee-lite/deploy.sh
  - deploy/jiuwenswarm-ee-lite/config/env.sh
  - deploy/jiuwenswarm-ee-lite/lib/process.sh
  - deploy/jiuwenswarm-ee-lite/lib/services.sh
  - deploy/jiuwenswarm-ee-lite/pod_shim/sitecustomize.py
  - deploy/jiuwenswarm-ee-lite/tools/seed_instance.py
  - deploy/jiuwenswarm-ee-lite/tools/mock_llm.py
  - deploy/jiuwenswarm-ee-lite/90-stop.sh
designs: []
design_note: "单机部署编排,无上游设计资产;关键取舍与上游 skew 补偿记录在本文"
created: 2026-12-09
---

# jiuwenswarm 企业版 lite 单机部署:纯 shell 编排 + 三仓克隆 + 一键 init

- 日期:2026-11-30 ~ 2026-12-09
- 涉及模块:deploy/jiuwenswarm-ee-lite(独立 shell 工程目录)

## 背景与动机

企业版完整部署依赖 K8s / Redis / MySQL,验证与演示场景过重。lite 版目标:
**一台机器(Git Bash / Linux shell + git + python + uv + nodejs)上,一条命令
把企业版全套服务拉起到可聊天状态**,并且满足三个硬约束:

1. 服务代码不走宿主机检出——从 git 仓克隆(gitcode openJiuwen develop 浅克隆),
   与本地工作区零耦合;开发者调试时经 `.env.custom` 把整仓定向到自己的检出。
2. 各仓开发节奏不同、依赖互斥——**每服务独立 venv + 各用各的 uv.lock**,
   跨仓冲突按仓隔离,不做 override 钉 SHA。
3. 全部产物(克隆/venv/库/日志/pid)收进 `run/` 一层,工程目录保持干净,
   `.gitignore` 一行搞定。

## 架构

### 服务拓扑与端口

```
浏览器 → manager_web :19003 (管理面前端)
       → user_web :19012 (enterprise app_web;WS/数据面隧道)
         → user_backend :19013 (enterprise_backend;cookie 找 gateway,盲隧道)
           → gateway :19000 (企业 Web 网关;用户面认证+实例准入内建)
             → runtime :8091 (会话编排;按需 spawn agentserver 子进程 pod)
identity :8770 (JWT)   manager :8765 (管理面 API)   mock LLM :65501
```

identity/manager/manager_web 与 runtime 同属 agent-runtime 仓;gateway 独立仓;
jiuwenswarm 仓承载 agentserver(pod)、user_backend、user_web。

### 目录与代码来源

```
deploy/jiuwenswarm-ee-lite/
├── deploy.sh  config/  lib/  pod_shim/  tools/  00~90-*.sh   ← 工程本身(入库)
└── run/                                                      ← 运行产物层(.gitignore 一行)
    ├── repos/{agent-runtime,agent-gateway,jiuwenswarm}       ← 三仓克隆(venv 在仓内)
    ├── data/      # identity/manager/gateway 库 + pod 工作区
    ├── logs/  pids/
```

`RUN_DIR` 统一派生(`config/env.sh`),`kill_pidfile` 按服务端口找真实
WINPID 后 `taskkill //T //F` 树杀(MSYS kill 只杀包装层,原生 python 会
孤儿存活;runtime 的 pod 子树随之同死)。

### 命令面(deploy.sh)

`init`(一键:清场→克隆→同步→构建→全栈→播种绑定→聊天验证,聊天有界重试
4×15s)、`up/down`(运行面)、`manager up/down`(管理面+用户面)、
`status [--watch|-w]`(服务表 + agentserver pod,数据源 runtime
`/visualization/*`)。内部脚本 00~90 是分步等价流程。

### dev 模式(.env.custom)

`MODE=dev` + `RUNTIME/GATEWAY/SWARM_CODE_PATH` 三仓各自独立:设了=整仓
(含 identity/manager/manager_web)定向到宿主机检出并跳过克隆/同步/uv sync;
仅 gateway 为 dev 时,pod 内 sdk 改 editable 挂向该检出。默认 product。

## 关键实现

### 依赖解析:双源 + 每 sync 后幂等顶升

- uv 主源清华镜像,`UV_INDEX=pypi.org` + `UV_INDEX_STRATEGY=
  unsafe-best-match` 跨源回落——镜像缺全新包(如 openai-codex)不再挂解析。
- gateway 企业面依赖走官方 extra:`uv sync --extra enterprise --extra a2a`
  (foundation 包自带 redis/pymysql 声明,不再手工补装)。
- 顶升块(supply-chain skew 补偿,上游追平后可删):
  - jiuwenswarm venv:`agent-gateway @ gateway clone tip`(sdk 字段预期)+
    `openjiuwen-runtime-foundation==0.1.2b3`(tip 的 harness 配置层 import
    `db.schema_migration`,b1 无,缺失 → gateway 配置读取层静默失败 →
    `model_not_configured`)。
  - runtime venv:`tzdata`(Windows zoneinfo 解析 session_manager 默认时区
    Asia/Shanghai,上游未按 win32 marker 声明)。
- par_run 子 shell 必须 `exit "$rc"`(否则 sync 失败被报"完成")。

### pod 兼容垫片(pod_shim/sitecustomize.py)

随 `LITE_POD_COMPAT_PATH` 注入 agentserver 子进程,解释器启动即生效:
①企业 checkpointer 硬拒 sqlite → 恒返 None(本地 sqlite);②team_store
企业模式回退本地库(两个命名空间);③兼容 import 全程 `redirect_stdout`
(workswarm 在 import 期向 stdout 打日志,会打穿 supervisor 的 stdout JSON
协议 → worker bring-up 永久失败)。

### 用户面准入(随 gateway tip 演化,2026-12-09)

准入权从 user_backend 上移到 gateway(user_plane_auth:企业版+runtime 模式
即启用):backend websocket_proxy 退化为盲隧道。gateway 启动强制
`GATEWAY_IDENTITY_CENTER_URL` / `GATEWAY_MANAGER_DB_TYPE=sqlite` /
`GATEWAY_MANAGER_DB_SQLITE_PATH`;准入读 manager 库 `user_access_instance_grant`
视图(带 cluster_id 列)并以 gateway 库 `cluster_identity` 唯一行确定自身身份。
**manager 推送尚未实现 cluster_identity 类型**(agent-runtime 全仓零引用)——
seed 直写该行(上游补齐后删除)。cookie 名 `jiuwenclaw_id → cluster_id`,
chat 工具双 cookie 兼容。

### 播种绑定(tools/seed_instance.py)

管理面↔运行面绑定的全部落库:实例(manager 注册 gateway/runtime 地址)+
identity 组织与成员 + 模型模板(mock LLM)+ Agent 模板/定义 + Agent/服务
资源(match user1)+ 授权 + gateway 库 cluster_identity。视图按 sqlite 方言
由 `provision_views` 供应(列名跟随用户面 Catalog 演化:cluster_id 重命名、
allow_custom_connector 增列)。

### 验证(init 全链)

空机器单命令 `./deploy.sh init` → `chat.final: 你好,我是mock-model助手`
(WS → user_web 隧道 → user_backend → gateway 用户面准入 → runtime 路由 →
pod 冷启动 → mock LLM)。已验证场景:product 首装、重复 init 幂等、
down 后零进程残留(树杀)。

## 已知时序窗与判别

- gateway cluster_identity 失败读有 30s 节流;建实例时 manager 的
  instance_data_lifecycle 还会推送 delete 旧行——seed 写行后 ≤30s 内聊天
  可能 403/503,init 的重试循环即为此设。判别:`握手拒绝 reason=
  user_plane_unavailable` 且直连 gateway 过 → 等 30s 重试。
- backend 隧道 403 + 直连 gateway 过 = cookie/协议名 skew;直连 503 =
  cluster_identity 未加载。

## 遗留(上游追平后可删)

1. manager 推送 cluster_identity(实现后删 seed 9.5 直写段)。
2. jiuwenswarm lock 追平 agent-gateway/foundation 版本预期(删顶升块)。
3. agent_runtime 按 win32 marker 声明 tzdata(删补装)。
4. 上游修掉 import 期 stdout 日志(删垫片 redirect_stdout)。
5. gitcode 补齐 LFS 对象(删 GIT_LFS_SKIP_SMUDGE)。
