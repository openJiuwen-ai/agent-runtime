# JiuwenSwarm 企业轻量版门禁指南

本文介绍基于 JiuwenSwarm 企业轻量版的代码合入门禁，适用于 agent-serving、agent-gateway、jiuwenswarm 三个仓库的代码提交者。内容包括门禁检测范围、三仓关联关系、兼容性提交规范、门禁失败定位、本地运行冒烟验证、门禁重跑命令、跨仓原子变更分步操作指引。

## 1 门禁简介

门禁主流程为 jiuwenswarm-ee-lite 的 `./deploy.sh smoke` 命令，流程如下：

1. 准备三仓代码：本仓库使用 PR 检出代码，其余两个仓库使用官方仓 develop 分支
2. 依赖同步：五个服务各自执行 `uv sync`
3. 服务拉起：identity、manager、runtime、gateway、user_backend 与 mock LLM
4. 数据播种：预置账号、实例链、模板发布、集群配置下发与模型绑定
5. 执行全部 e2e 用例：服务存活、绑定落库、WS 握手、全链聊天等冒烟用例

门禁验证的是三仓代码组合后的系统可用性。门禁失败表示本 PR 代码与其他两仓 develop 分支的组合存在问题。

**说明：smoke 不包含前端构建，前端编译问题不在门禁检测范围内**

### 1.1 门禁入口脚本

门禁入口脚本在 lite 工具目录 `ci/` 下，每个仓库一个，最终都汇到共用的 `ci/run-smoke.sh` 执行冒烟：

| 仓库 | 门禁入口脚本 |
|---|---|
| agent-serving | `ci/runtime.sh` |
| agent-gateway | `ci/gateway.sh` |
| jiuwenswarm | `ci/jiuwenswarm.sh` |

## 2 三仓关联关系

三个仓库包含的服务与职责：

| 仓库 | 包含服务 | 职责 |
|---|---|---|
| agent-serving | runtime、identity_center、manager、manager_web | 会话编排、资源管理、账号认证、管理面接口，负责拉起 agentserver 子进程 |
| agent-gateway | gateway | 用户面准入（WS 握手）、请求转发 |
| jiuwenswarm | agentserver、user_backend、user_web | pod 执行、用户面接口与页面 |

主要接口关联点。修改接口前需评估对端仓库的影响：

| 关联点 | 说明 |
|---|---|
| gateway → agent-serving | 网关调用 runtime 管理接口完成会话创建与实例查询 |
| agent-serving → jiuwenswarm | runtime 服务以子进程方式拉起 jiuwenswarm 的 agentserver 模块 |
| gateway ↔ jiuwenswarm | 用户面聊天链路经网关准入进入 agentserver |
| manager.db 数据共享 | 管理面、网关、用户面共用同一数据库中的实例绑定与 cluster_identity 数据 |

## 3 兼容性提交规范

提交规则：PR 合入后，其余两个仓库不做任何代码修改，其门禁必须保持通过。

### 3.1 禁止做法

gateway 直接改为调用新接口，同时在 jiuwenswarm 仓新增新接口，两个 PR 同时提交。

- 此方式下 gateway 仓的门禁失败，因为 jiuwenswarm 仓的 develop 分支尚无新接口；
- 两个 PR 必须同时合入，否则任一方单独合入都会导致主线处于中间状态，阻塞其他同学的 PR 通过门禁。

### 3.2 标准做法：三步提交

**原则：所有的代码提交都保证三个仓库的develop分支处于可用状态。**

以 gateway 调用 jiuwenswarm（agentserver）的接口变更为例：

| 步骤 | 仓库 | 变更内容 | 门禁通过原因 |
|---|---|---|---|
| 1 | jiuwenswarm | 新增新接口，保留旧接口 | gateway@develop 仍调用旧接口，旧接口可用 |
| 2 | agent-gateway | 切换为调用新接口 | jiuwenswarm@develop 同时存在新旧接口 |
| 3 | agent-gateway | 删除旧接口 | 已无调用方 |

每一步合入后，三个仓库主线均处于完整可用状态。

![兼容性提交](兼容性提交.png)


### 3.3 逃生通道

接口变更确实无法拆分为兼容步骤时，使用**第 6 节**的门禁重跑命令将其他仓库指向个人分支完成门禁验证；完整操作手册见**第 7 节**跨仓原子变更分步操作指引。

操作步骤：

1. gateway 直接改为调用新接口，同时在 jiuwenswarm 仓新增新接口，两个 PR 同时提交。
2. 两个 PR 执行冒烟失败。
3. 参考**第 5 节**在个人仓冒烟验证通过，有可能同时需要适配轻量版代码或冒烟用例代码，涉及的话则需要在 agent-serving 也创建对应 PR。
4. 分别在各个 PR 下使用 ci-pipeline 命令并指定其他仓为个人仓，使所有 PR 门禁运行成功。
5. 所有 PR 合入。

**注意：主线不可用的中间状态会阻塞其他同学执行门禁，需尽可能减少持续时间。**

![非兼容性提交](非兼容性提交.png)

## 4 门禁失败定位

### 4.1 确认失败阶段

门禁日志按 `[step]` 输出阶段信息，最后一条 `[step]` 即失败阶段：

| 阶段 | 常见原因 |
|---|---|
| 克隆/更新三仓 | 网络异常；重跑参数中仓库地址或分支错误 |
| 依赖同步 uv sync | 镜像源超时；仓库代码与 uv.lock 不一致 |
| 拉起服务 | 服务进程启动失败，日志尾部输出具体报错 |
| 数据播种 seed | 接口变更导致实例或绑定创建失败 |
| e2e 用例 | 根据失败用例名称对照下一节 |

### 4.2 对照失败现象

门禁失败时自动输出相关日志的最后几十行，先阅读该部分再定位：

| 失败现象 | 原因 | 处理方式 |
|---|---|---|
| 服务启动失败，日志出现 ImportError / ModuleNotFoundError | 代码使用了 uv.lock 之外的依赖，或模块名称变更 | 核对本仓 pyproject 与 uv.lock 和代码的一致性；其他仓库的问题联系对应同学 |
| e2e 用例返回 HTTP 4xx / 5xx | 接口路径、参数、返回结构变更 | 按照兼容性提交规范评估接口变更影响面 |
| chat-final / gateway-ws-handshake 用例失败 | WS 准入、token 或消息协议变更 | gateway 准入与 agentserver 消息协议变更需重点自查 |
| uv sync 重试后仍失败 | 网络或镜像源抖动 | 原样重跑 |
| 克隆失败 | 网络异常或重跑参数错误 | 检查参数拼写与分支是否存在 |

## 5 本地运行冒烟验证

门禁失败后先在本地完成修复，再执行本地冒烟验证，通过后再推送代码触发门禁。

1. 本地执行 smoke 验证：

```bash
# 检出 agent-serving 仓代码
git clone https://gitcode.com/openJiuwen/agent-runtime.git

# 进入 JiuwenSwarm 企业轻量版目录
cd deploy/jiuwenswarm-ee-lite

# 执行 smoke
./deploy.sh smoke
```

**代码使用本地检出**：在 `deploy/jiuwenswarm-ee-lite/.env.custom` 文件中设置 `MODE=dev` 及对应仓库的 CODE_PATH，路径指向本地检出目录，跳过远端拉取。CODE_PATH 变量说明：

| 变量 | 覆盖范围 |
|---|---|
| RUNTIME_CODE_PATH | agent-serving 仓，含 runtime、identity_center、manager、manager_web |
| GATEWAY_CODE_PATH | agent-gateway 仓 |
| SWARM_CODE_PATH | jiuwenswarm 仓 |

**代码使用远端个人仓**：不设置 CODE_PATH 变量时，可自定义仓库地址，用于工具自动检出并更新：

| 变量              | 说明                   | 默认值                                           |
| ----------------- | ---------------------- | ------------------------------------------------ |
| RUNTIME_URL       | agent-serving 仓库地址 | https://gitcode.com/openJiuwen/agent-runtime.git |
| RUNTIME_BRANCH    | agent-serving 分支     | develop                                          |
| GATEWAY_URL       | agent-gateway 仓库地址 | https://gitcode.com/openJiuwen/agent-gateway.git |
| GATEWAY_BRANCH    | agent-gateway 分支     | develop                                          |
| JIUWENSWARM_URL    | jiuwenswarm 仓库地址   | https://gitcode.com/openJiuwen/jiuwenswarm.git   |
| JIUWENSWARM_BRANCH | jiuwenswarm 分支       | develop                                          |

示例：验证 gateway 仓库代码：

```bash
# 修改.env.custom
MODE=dev 
GATEWAY_CODE_PATH=/path/to/agent-gateway 

# 运行冒烟测试
./deploy.sh smoke
```

2. 本地通过后推送代码，门禁自动触发
3. 通过标准：9 个用例全部 PASS，输出 `smoke 完成:系统从零拉起并通过全部 e2e 用例`
4. 本地验证仍失败时回到第 4 节继续定位

## 6 门禁重跑命令

### 6.1 自动触发

提交 PR 与更新 PR 代码时自动触发。

### 6.2 手动重跑

在 PR 评论框输入如下命令：

```
ci-pipeline
<!--
RUNTIME_URL=
RUNTIME_BRANCH=
GATEWAY_URL=
GATEWAY_BRANCH=
JIUWENSWARM_URL=
JIUWENSWARM_BRANCH=
-->
```

### 6.3 参数说明

门禁组合由以下六个环境变量控制：

| 变量 | 说明 | 默认值 |
|---|---|---|
| RUNTIME_URL | agent-serving 仓库地址 | https://gitcode.com/openJiuwen/agent-runtime.git |
| RUNTIME_BRANCH | agent-serving 分支 | develop |
| GATEWAY_URL | agent-gateway 仓库地址 | https://gitcode.com/openJiuwen/agent-gateway.git |
| GATEWAY_BRANCH | agent-gateway 分支 | develop |
| JIUWENSWARM_URL | jiuwenswarm 仓库地址 | https://gitcode.com/openJiuwen/jiuwenswarm.git |
| JIUWENSWARM_BRANCH | jiuwenswarm 分支 | develop |

参数规则：

1. 本仓库对应的 URL 与 BRANCH 不允许修改，本仓库代码固定使用 PR 检出。
3. 参数仅对本次重跑生效，下次自动触发恢复默认组合

示例：

```
# 在gateway仓库PR下评论，将 jiuwenswarm 指向个人分支
ci-pipeline
<!--
JIUWENSWARM_URL=xxx
JIUWENSWARM_BRANCH=xxx
-->
```

## 7 跨仓原子变更分步操作指引

适用于变更**无法拆分为兼容步骤**、需要三个仓原子改动的场景（即 3.3 节逃生通道的完整操作手册），由 AI 辅助定位与修复，人为把控修复逻辑的正确性。

### 第一步：准备个人仓三仓

在 GitCode 上把三个官方仓 fork 到个人名下，**个人仓设置为公开状态**，分别检出三仓到本地目录：

- **提 PR 的仓库**：检出/修改修复代码

- **其他仓库**：同步到官方 develop 最新

### 第二步：修改 .env.custom 指向三仓

进入 lite 工具目录：
```
cd <agent-serving 个人检出目录>/deploy/jiuwenswarm-ee-lite
```

修改 .env.custom 文件中的对应变量：
```
MODE=dev
RUNTIME_CODE_PATH=<agent-serving 个人检出目录>
GATEWAY_CODE_PATH=<agent-gateway 个人检出目录>
SWARM_CODE_PATH=<jiuwenswarm 个人检出目录>
```

三仓全部指向本地检出后，冒烟跑的就是你手上这份代码组合。

### 第三步：运行冒烟测试，AI 定位修复

```bash
./deploy.sh smoke
```

- 失败后由 AI 按第 4 节的方法定位
- **修复逻辑的取舍需人为把控**（如果不确认修改的影响严重性或架构合理性，请联系 JiuwenSwarm 企业版 SE 或agent-serving仓库Committer寻求帮助）
- 迭代至 smoke 全部用例通过

### 第四步：回退 .env.custom，三仓修复提交到个人远端

- `.env.custom` 的改动为本地调试配置，**不要提交！**
- 三个仓的修复分别 commit 并 push 到对应的个人 fork

### 第五步：提 PR 到主仓，评论区指定个人仓

三个修复分别提 PR 到官方主仓。**不需要等门禁运行完成**，提完直接在每个 PR 下评论：

```
ci-pipeline
<!--
RUNTIME_URL=https://gitcode.com/<个人名>/agent-runtime.git
RUNTIME_BRANCH=<修复分支>
GATEWAY_URL=https://gitcode.com/<个人名>/agent-gateway.git
GATEWAY_BRANCH=<修复分支>
JIUWENSWARM_URL=https://gitcode.com/<个人名>/jiuwenswarm.git
JIUWENSWARM_BRANCH=<修复分支>
-->
```

- 本仓的 URL/BRANCH 留空或不填（门禁固定使用本仓 PR 检出，填了也无效）
- 其余两仓填个人 fork 地址与修复分支，**个人仓必须为公开状态**（门禁要在 CI 上克隆）
- 空值或不填的变量不设置，回落官方 develop

### 第六步：等门禁全绿，知会 committer 合入

- 等三个 PR 的门禁全部运行成功
- 知会 committer，**三个仓库的 PR 进行合入**
- **注意：保证各仓 PR 合入中间态持续时间尽可能短（中间态会阻塞其他同学执行门禁，见 3.3 节）**

## 8 相关文档

JiuwenSwarm 企业轻量版介绍 https://gitcode.com/openJiuwen/agent-runtime/blob/develop/deploy/jiuwenswarm-ee-lite/README.md
