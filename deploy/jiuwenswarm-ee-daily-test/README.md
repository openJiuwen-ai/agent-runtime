# JiuwenSwarm 每日 E2E 自动化测试

一条命令完成 JiuwenSwarm 企业版的部署与端到端验证：清理环境 → 部署指定版本 → 管理面自动配置 → 用户面真实对话冒烟，全程截图留证。

## 测试内容

| 阶段 | 验证点 |
|---|---|
| 1. 清理环境 | 删除旧版本镜像（kubectl 起一次性特权 Pod 进节点清理，免 SSH）、namespace、数据库，保证干净起点 |
| 2. 流水线检查 | 预拉取 9 个组件镜像，核对是否为当日构建（仅每日构建版本） |
| 3. 下载部署 | 下载部署工具 zip，`up` + `manager up` 拉起全部组件 |
| 4. 健康检查 | 所有 Pod 均须 Running 且未进入删除流程。仅受管 `agent-memory` 在启动探针通过后可等待首次配置，其余容器均须 Ready |
| 5. 发现地址 | 获取管理面和用户面的 Route 或 NodePort |
| 6. 配置管理面 | 创建组织、导入模型、创建并发布 Agent 模板、导入并发布运行时模板、完成集群向导后下发配置，并等待 Gateway、Runtime 与 AgentServer Ready。部署受管 Memory 时把记忆配置写入集群草稿，再发布并下发集群配置，验收 Memory Ready |
| 7. 用户面冒烟 | user1 登录用户面：发送「你好」验证对话；`bash` 工具执行 `ls -la` 验证沙箱；`write-file` 工具写文件验证沙箱，每步展开工具调用详情截图 |

## 快速开始

```bash
# 1. 配置模型服务凭据（必选，一次即可）
echo 'sk-xxxx' > conf/model-api-key && chmod 600 conf/model-api-key

# 2. 一键全流程（默认测试每日构建的 0.0.1）
./run.sh
```

前置条件：本机能执行 `kubectl` 且对目标集群有管理员权限（节点镜像清理在集群内起一次性特权 Pod 完成，无需 SSH 免密——SSH+ctr 通道仅作无 Pod 创建权限时的回退）；`node≥18`、`python3`、`unzip` 已安装。web 自动化依赖（chromium 系统库/playwright/中文字体）会在首次运行时自动探测安装，Debian/Ubuntu 走 `apt`、openEuler/RHEL 走 `dnf`。

## 运行方式

**1. `./run.sh`（每日构建验证）**

默认测试 `conf/config.env` 里 `DAILY_BUILD_VERSION`（默认 `0.0.1`）：

- 下载部署工具 zip 并解压部署（包名形如 `JiuwenSwarm_DeployTool_OCP_0.0.1_arm64.zip`）
- 部署前校验 9 个组件镜像是否为**当日构建**，非当日视为流水线失败并中止（`PREFETCH_STRICT=0` 可降级为警告继续）
- 适用场景：每天验证当日流水线产物。

**2. `VERSION=<版本号> ./run.sh`（出包验证）**

测试任意指定版本，如 `VERSION=0.1.0.beta01 ./run.sh`（版本号只是举例）：

- 下载部署工具 zip 并解压部署（包名形如 `JiuwenSwarm_DeployTool_OCP_0.1.0.beta01_arm64.zip`）
- 自动跳过流水线日期检查（该检查仅针对每日构建版本 0.0.1）
- **默认不清理镜像**（防误删正式产物或他人环境正在使用的镜像）；确需清理：`FORCE_IMAGE_CLEAN=1 ./run.sh`
- 适用场景：出包后验证该版本可正常部署并端到端跑通。

**3. `DEPLOY_DIR=/path/to/dir ./run.sh`（开发特性后的验证）**

- 跳过下载、解压与镜像清理，直接用该目录里的 deploy.sh 部署
- **禁止与 VERSION 同时指定**：版本从目录名自动推导，部署的镜像与配置由该目录的 `.env.custom` 决定
- **默认不清理镜像**（预置环境镜像可能正被使用）；确需清理：`FORCE_IMAGE_CLEAN=1 ./run.sh`，清理范围以该目录 `.env.custom` 的 `VERSION` 字段为准（未定义则跳过）
- 部署前可手动修改该目录的 `.env.custom`（替换镜像、调整参数等），脚本会用改后的配置渲染部署
- 适用场景：开发特性后的验证——把本地构建/改过的部署工具目录交给脚本，端到端验证特性效果。

> 以上变量也可在 `conf/config.env` 里持久配置。

## 分步执行

`./run.sh health` 每轮只读取一次 Pod 列表。对于带有 `app=jiuwenswarm-agent-memory` 标签的 Pod，只有名为 `agent-memory` 且显式配置非空 `AGENT_RUNTIME_URL` 的容器适用例外。若该容器尚未 Ready，但 `started=true` 且 `state.running.startedAt` 非空，日志会单列待配置状态。历史重启次数大于零时会告警。已经 Ready 的容器按普通就绪统计。

第 4 步只确认受管 Memory 通过了控制端口 `8138` 的启动探针。第 6 步 `./run.sh config` 按管理面版本管理流程配置：模板保存只写草稿，绑定前必须发布版本；集群向导保存同样只写草稿，最后一步要点「下发配置」。向导勾选只表示配置已保存和组件可连通。已有集群会重新进入向导，在最后一步下发；当前生效且没有草稿时跳过下发。下发后等待 Gateway、Runtime 和至少一个 AgentServer Pod Ready，再执行以下 Memory 验收。

- 未部署 Memory 或使用独立模式时跳过记忆配置。查询 Pod 失败会中止测试。
- 首次配置时最多等待 30 秒获取可发布的配置规范。随后用独立的 30 秒选择记忆抽取模型 `jiuwenswarm-model` 并「预览变更」，保留部署默认向量模型。预览成功后点击「保存」写入集群草稿，再发布并下发集群配置。遇到 `MEMORY_BASELINE_UNKNOWN` 时，需核实部署侧向量索引状态。
- 重跑时沿用已有发布版本。最多等待 60 秒确认该版本生效，再给页面 5 秒显示「全部已生效」。随后通过 `kubectl wait` 等待所有 Memory Pod Ready（最多 60 秒），成功后保存 `memory-config-published` 截图。此流程验证配置下发和业务端口 `8137` 就绪，未验证记忆读写或向量检索效果。

```bash
./run.sh clean        # 1. 仅清理
./run.sh prefetch     # 2. 仅预拉取+流水线检查
./run.sh deploy       # 3. 仅下载+部署
./run.sh health       # 4. 仅健康检查
./run.sh discover     # 5. 仅发现 web 暴露地址（Route/NodePort）
./run.sh config       # 6. 仅管理面配置（admin）
./run.sh chat         # 7. 仅用户面聊天冒烟（user1）
./run.sh chat --headed   # 有头浏览器（调试用）
```

## 离线回归

在本目录下运行。浏览器测试模拟管理面页面、管理接口和 `kubectl`。测试前需安装 pytest、`web/` 与 `applications/manager/manager_web/` 的 npm 依赖，并准备 Playwright Chromium 或本机 Chrome。

```bash
python3 -m pytest -q tests/test_health_check.py
node --test web/tests/memory_config.test.mjs
node --test web/tests/config_deploy.test.mjs
```

## 运行产物

每次运行在 `runs/<YYYYMMDD-HHMMSS>/` 下产生独立目录：

```
runs/20261209-153206/
├── logs/                  # 各阶段独立日志
│   ├── 01-clean.log
│   ├── ...
│   └── 08-user-smoke.log
├── screenshots/           # 每个配置步骤成功后的截图 + 失败现场图（*-fail）
├── deploy-tool/           # 部署工具 zip + 解压目录（本次运行独立一份）
└── .endpoints             # 各环境 NodePort 地址
```

截图即验收依据：每个配置步骤一张成功后的图（模板发布、集群向导各步和下发配置各一张），失败时自动追加带 `-fail` 后缀的现场图。运行目录按 `LOG_RETENTION_DAYS`（默认 30 天）自动滚动清理。

## 配置

所有配置集中在 `conf/config.env`（含各项默认值与注释），常用项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `VERSION` | `0.0.1` | 部署工具版本，决定下载与镜像 tag |
| `DEPLOY_DIR` | （空） | 测试已解压部署工具目录 |
| `NAMESPACE` | `jiuwenswarmtest` | 部署命名空间 |
| `MODEL_CRED_FILE` | `conf/model-api-key` | 模型服务凭据文件（不入仓） |
| `CLEAN_DB` | `1` | 清理时是否删除数据库（`0` 保留，用于兼容性测试） |
| `FORCE_IMAGE_CLEAN` | `0` | 镜像清理保护开关：非每日构建版本 / 预置 DEPLOY_DIR 场景默认不删镜像，`1` 强制清理 |
| `PREFETCH_STRICT` | `1` | 流水线检查失败是否中止（`0` 仅警告） |
| `LOG_RETENTION_DAYS` | `30` | 运行目录保留天数 |

命令行临时覆盖优先于配置文件：`VERSION=0.0.18g PREFETCH_STRICT=0 ./run.sh`。
