# JiuwenSwarm 每日 E2E 自动化测试

一条命令完成 JiuwenSwarm 企业版的部署与端到端验证：清理环境 → 部署指定版本 → 管理面自动配置 → 用户面真实对话冒烟，全程截图留证。

## 测试内容

| 阶段 | 验证点 |
|---|---|
| 1. 清理环境 | 删除旧版本镜像（kubectl 起一次性特权 Pod 进节点清理，免 SSH）、namespace、数据库，保证干净起点 |
| 2. 流水线检查 | 预拉取 9 个组件镜像，核对是否为当日构建（仅每日构建版本） |
| 3-4. 下载部署 | 下载部署工具 zip，`up` + `manager up` 拉起全部组件 |
| 5. 健康检查 | 所有 pod Running + Ready |
| 6. 配置管理面 | 自动创建组织（user1 加入）、导入模型、创建 Agent模板、导入运行时模板、集群四步向导（接入服务/集群准入/Agent资源/运行资源） |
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

适用场景：每天验证当日流水线产物。

**2. `VERSION=<版本号> ./run.sh`（回归历史版本）**

测试任意指定版本，如 `VERSION=0.0.17g ./run.sh`（`0.0.17g` 只是举例）：

- 下载部署工具 zip 并解压部署（包名形如 `JiuwenSwarm_DeployTool_OCP_0.0.17g_arm64.zip`）
- 自动跳过流水线日期检查（历史版本镜像是旧产物属正常）

适用场景：回归测试某个历史版本。

**3. `DEPLOY_DIR=/path/to/dir ./run.sh`** —— 使用已解压好的部署工具目录：

- 跳过下载、解压与镜像清理，直接用该目录里的 deploy.sh 部署
- **无需指定版本号**：部署的镜像与配置由该目录的 `.env.custom` 决定
- 部署前可手动修改该目录的 `.env.custom`（替换镜像、调整参数等），脚本会用改后的配置渲染部署
- 适用场景：部署包已手动准备好、需要替换镜像或自定义 `.env.custom` 的场景

> 以上变量也可在 `conf/config.env` 里持久配置。

## 分步执行

```bash
./run.sh clean        # 1. 仅清理
./run.sh prefetch     # 2. 仅预拉取+流水线检查
./run.sh deploy       # 3,4. 仅下载+部署
./run.sh health       # 5. 仅健康检查
./run.sh discover     # 6. 仅发现 web 暴露地址（Route/NodePort）
./run.sh config       # 7. 仅管理面配置（admin）
./run.sh chat         # 8. 仅用户面聊天冒烟（user1）
./run.sh chat --headed   # 有头浏览器（调试用）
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

截图即验收依据：每个配置步骤一张成功后的图（集群四步各一张），失败时自动追加带 `-fail` 后缀的现场图。运行目录按 `LOG_RETENTION_DAYS`（默认 30 天）自动滚动清理。

## 配置

所有配置集中在 `conf/config.env`（含各项默认值与注释），常用项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `VERSION` | `0.0.1` | 部署工具版本，决定下载与镜像 tag |
| `DEPLOY_DIR` | （空） | 测试已解压部署工具目录 |
| `NAMESPACE` | `jiuwenswarmtest` | 部署命名空间 |
| `MODEL_CRED_FILE` | `conf/model-api-key` | 模型服务凭据文件（不入仓） |
| `CLEAN_DB` | `1` | 清理时是否删除数据库（`0` 保留，用于兼容性测试） |
| `PREFETCH_STRICT` | `1` | 流水线检查失败是否中止（`0` 仅警告） |
| `LOG_RETENTION_DAYS` | `30` | 运行目录保留天数 |

命令行临时覆盖优先于配置文件：`VERSION=0.0.18g PREFETCH_STRICT=0 ./run.sh`。
